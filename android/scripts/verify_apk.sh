#!/usr/bin/env bash
# SCOPE release APK 校验：签名 / ABI / 版本 / 体积 / 权限（计划书 §9.2 / §9.3 / §9.4）。
#
# CI（.github/workflows/android.yml）与本机共用这一份，避免「CI 绿了本机没验」。
#
# 用法:
#   bash android/scripts/verify_apk.sh [APK]
#   默认 APK: android/app/build/outputs/apk/release/app-release.apk
#
# 环境变量（都可覆盖）:
#   MAX_APK_BYTES=12582912      体积上限，默认 12 MiB（计划书 §9.4 门禁）
#   MIN_APK_BYTES=8388608       低于此值只告警（疑似漏打 ML Kit 模型）
#   EXPECT_PACKAGE / EXPECT_ABI / EXPECT_MIN_SDK / EXPECT_TARGET_SDK
#   EXPECT_VERSION_NAME / EXPECT_VERSION_CODE   默认由 android/version.properties 推导
#   AAPT2 / APKSIGNER           显式指定 build-tools 可执行文件（否则取 ANDROID_HOME 下最新 build-tools）
#
# 退出码: 0 全部断言通过；1 有断言失败（逐条打印）。
set -uo pipefail

android_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
apk="${1:-${android_dir}/app/build/outputs/apk/release/app-release.apk}"

MAX_APK_BYTES="${MAX_APK_BYTES:-12582912}"
MIN_APK_BYTES="${MIN_APK_BYTES:-8388608}"
EXPECT_PACKAGE="${EXPECT_PACKAGE:-com.scope.scanner}"
EXPECT_ABI="${EXPECT_ABI:-arm64-v8a}"
EXPECT_MIN_SDK="${EXPECT_MIN_SDK:-26}"
EXPECT_TARGET_SDK="${EXPECT_TARGET_SDK:-35}"
# 白名单 = 源码清单声明的 CAMERA / INTERNET + 两个库自动注入项：
#   DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION  <- androidx.core（signature 级，自用）
#   ACCESS_NETWORK_STATE                      <- com.google.android.datatransport（ML Kit 上报）
# 两者都不是设备能力；出现任何其他权限（存储 / 定位 / 通讯录 / 相机扩展）仍然失败。
ALLOWED_PERMISSIONS="${ALLOWED_PERMISSIONS:-android.permission.CAMERA android.permission.INTERNET android.permission.ACCESS_NETWORK_STATE ${EXPECT_PACKAGE}.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION}"

fails=0
checks=0
ok()   { checks=$((checks + 1)); echo "  [ OK ] $1"; }
bad()  { checks=$((checks + 1)); fails=$((fails + 1)); echo "  [FAIL] $1"; }
warn() { echo "  [WARN] $1"; }
section() { echo; echo "== $1 =="; }

# ---- 期望版本号：version.properties（major*10000 + minor*100 + patch）----
version_name="${EXPECT_VERSION_NAME:-}"
if [ -z "$version_name" ] && [ -f "${android_dir}/version.properties" ]; then
  version_name="$(awk -F= '/^version[.]name=/{print $2; exit}' "${android_dir}/version.properties" | tr -d '[:space:]')"
fi
version_code="${EXPECT_VERSION_CODE:-}"
if [ -z "$version_code" ] && [[ "$version_name" =~ ^([0-9]+)[.]([0-9]+)[.]([0-9]+)$ ]]; then
  version_code=$((10#${BASH_REMATCH[1]} * 10000 + 10#${BASH_REMATCH[2]} * 100 + 10#${BASH_REMATCH[3]}))
fi

# ---- build-tools 定位 ----
find_build_tool() {
  local name="$1" override="$2" sdk_root newest
  if [ -n "$override" ]; then printf '%s' "$override"; return 0; fi
  sdk_root="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
  if [ -n "$sdk_root" ] && [ -d "${sdk_root}/build-tools" ]; then
    newest="$(ls -1 "${sdk_root}/build-tools" 2>/dev/null | sort -V | tail -1)"
    if [ -n "$newest" ] && [ -x "${sdk_root}/build-tools/${newest}/${name}" ]; then
      printf '%s' "${sdk_root}/build-tools/${newest}/${name}"; return 0
    fi
  fi
  command -v "$name" 2>/dev/null
}
aapt2="$(find_build_tool aapt2 "${AAPT2:-}")"
apksigner="$(find_build_tool apksigner "${APKSIGNER:-}")"

section "APK"
if [ -f "$apk" ]; then
  bytes=$(stat -c %s "$apk")
  human=$(awk -v b="$bytes" 'BEGIN{printf "%.2f MiB", b / 1048576}')
  ok "存在: $apk ($bytes 字节 / $human)"
else
  bad "找不到 APK: $apk"
  echo
  echo "断言失败 $fails / $checks"
  exit 1
fi

section "签名 (apksigner verify / --print-certs)"
if [ -z "$apksigner" ]; then
  bad "找不到 apksigner（设 APKSIGNER=... 或导出 ANDROID_HOME / ANDROID_SDK_ROOT）"
else
  if verify_out=$("$apksigner" verify --verbose --print-certs "$apk" 2>&1); then
    ok "apksigner verify 通过（${apksigner}）"
    printf '%s\n' "$verify_out" | grep -E '^Verified using v[0-9] scheme' | sed 's/^/         /'
    digest=$(printf '%s\n' "$verify_out" | awk -F': ' '/^Signer #1 certificate SHA-256 digest:/{print $2; exit}')
    if [ -n "$digest" ]; then echo "         signer SHA-256: $digest"; fi
    for scheme in v2 v3; do
      if printf '%s\n' "$verify_out" | grep -q "APK Signature Scheme $scheme): true"; then
        ok "APK Signature Scheme $scheme 已启用"
      else
        bad "APK Signature Scheme $scheme 未启用（计划书 §9.3 要求 v2/v3）"
      fi
    done
  else
    bad "apksigner verify 失败"
    printf '%s\n' "$verify_out" | sed 's/^/         /'
  fi
fi

section "aapt2 badging / 版本 / ABI"
if [ -z "$aapt2" ]; then
  bad "找不到 aapt2（设 AAPT2=... 或导出 ANDROID_HOME / ANDROID_SDK_ROOT）"
  badging=""
else
  if badging="$("$aapt2" dump badging "$apk" 2>/dev/null)"; then
    ok "aapt2 dump badging 可用（${aapt2}）"
  else
    bad "aapt2 dump badging 失败（${aapt2}）"
    badging=""
  fi
fi

package_line=$(printf '%s\n' "$badging" | head -1)
pkg=$(printf '%s\n' "$package_line" | tr ' ' '\n' | awk -F"'" '/^name=/{print $2; exit}')
badged_version_code=$(printf '%s\n' "$package_line" | tr ' ' '\n' | awk -F"'" '/^versionCode=/{print $2; exit}')
badged_version_name=$(printf '%s\n' "$package_line" | tr ' ' '\n' | awk -F"'" '/^versionName=/{print $2; exit}')
badged_min_sdk=$(printf '%s\n' "$badging" | awk -F"'" '/^(minSdkVersion|sdkVersion):/{print $2; exit}')
badged_target_sdk=$(printf '%s\n' "$badging" | awk -F"'" '/^targetSdkVersion:/{print $2; exit}')
native_code=$(printf '%s\n' "$badging" | awk -F"'" '/^native-code:/{for (i = 2; i <= NF; i += 2) printf "%s ", $i; exit}')

[ "$pkg" = "$EXPECT_PACKAGE" ] && ok "applicationId: $pkg" || bad "applicationId 期望 ${EXPECT_PACKAGE}，实际 '$pkg'"
[ "$badged_version_name" = "$version_name" ] && ok "versionName: $badged_version_name" || bad "versionName 期望 ${version_name}，实际 '$badged_version_name'"
[ "$badged_version_code" = "$version_code" ] && ok "versionCode: ${badged_version_code}（规则 major*10000+minor*100+patch）" || bad "versionCode 期望 ${version_code}，实际 '$badged_version_code'"
[ "$badged_min_sdk" = "$EXPECT_MIN_SDK" ] && ok "minSdkVersion: $badged_min_sdk" || bad "minSdk 期望 ${EXPECT_MIN_SDK}，实际 '$badged_min_sdk'"
[ "$badged_target_sdk" = "$EXPECT_TARGET_SDK" ] && ok "targetSdkVersion: $badged_target_sdk" || bad "targetSdk 期望 ${EXPECT_TARGET_SDK}，实际 '$badged_target_sdk'"

if printf '%s' "$native_code" | grep -q "$EXPECT_ABI"; then
  ok "native-code 含 ${EXPECT_ABI}（aapt2: ${native_code}）"
else
  bad "native-code 缺 ${EXPECT_ABI}（实际: '$native_code'）"
fi

section "APK 内容（lib/ 只允许一个 ABI）"
if lib_abis=$(unzip -Z1 "$apk" | awk -F/ '/^lib\//{print $2}' | sort -u); then
  extra=$(printf '%s\n' "$lib_abis" | grep -vx "$EXPECT_ABI" | grep -v '^$' | tr '\n' ' ' || true)
  if [ -z "$extra" ]; then
    ok "lib/ 只有 $EXPECT_ABI"
  else
    bad "lib/ 出现额外 ABI: $extra"
  fi
fi
if unzip -Z1 "$apk" | grep -qx "assets/spec-seed/manifest.seed.json"; then
  ok "种子包已打进 APK（assets/spec-seed/manifest.seed.json）"
else
  bad "APK 里没有 assets/spec-seed/manifest.seed.json（种子包漏打）"
fi

# 权限口径（评审 R4）：源码清单只有 CAMERA + INTERNET，但**合并后的 APK 实际 4 条**——
#   + android.permission.ACCESS_NETWORK_STATE（com.google.android.datatransport 注入，ML Kit 上报链路）
#   + <applicationId>.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION（androidx.core 注入，signature 级自用）
# 见 android/README.md §3 与 docs/android/ci.md §6。下面标题的数量与列表都从 ALLOWED_PERMISSIONS 算，
# 不允许再手写「仅 CAMERA + INTERNET」这种旧口径（改白名单时标题自动跟上）。
allowed_count=$(printf '%s' "$ALLOWED_PERMISSIONS" | wc -w | tr -d ' ')
section "权限（合并清单实际 ${allowed_count} 条；源码清单只有 CAMERA + INTERNET）"
echo "  白名单（${allowed_count} 条）: $ALLOWED_PERMISSIONS"
perm_bad=""
for perm in $(printf '%s\n' "$badging" | awk -F"'" '/^uses-permission:/{print $2}'); do
  case " $ALLOWED_PERMISSIONS " in
    *" $perm "*) ;;
    *) perm_bad="$perm_bad $perm" ;;
  esac
done
perm_list=$(printf '%s\n' "$badging" | awk -F"'" '/^uses-permission:/{printf "%s ", $2}')
if [ -z "$perm_bad" ]; then
  ok "权限清单符合白名单: $perm_list"
else
  bad "出现白名单外权限:$perm_bad"
fi

section "体积门禁（计划书 §9.4）"
max_human=$(awk -v b="$MAX_APK_BYTES" 'BEGIN{printf "%.0f MiB", b / 1048576}')
min_human=$(awk -v b="$MIN_APK_BYTES" 'BEGIN{printf "%.0f MiB", b / 1048576}')
if [ "$bytes" -le "$MAX_APK_BYTES" ]; then
  ok "体积 $human <= 上限 $max_human"
else
  bad "体积 $human 超过上限 ${max_human}（$MAX_APK_BYTES 字节），需要在发版说明里解释或瘦身"
fi
if [ "$bytes" -lt "$MIN_APK_BYTES" ]; then
  warn "体积 $human < ${min_human}，疑似漏打 ML Kit 模型（计划书 §9.4：< 8 MB 视为异常）"
fi

echo
echo "APK 校验: $((checks - fails))/$checks 通过，$fails 失败"
if [ "$fails" -gt 0 ]; then exit 1; fi
exit 0
