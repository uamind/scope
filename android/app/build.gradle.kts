import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    // t9：Room 的注解处理器走 KAPT（与 Kotlin 版本绑死，避免 KSP 版本矩阵再引入一个变量）。
    // kapt 随 kotlin-gradle-plugin 一起在 classpath 上，这里只 apply、不能再写 version。
    id("org.jetbrains.kotlin.kapt")
}

// ---------------------------------------------------------------------------
// 版本号：唯一来源 android/version.properties（计划书 §9.5）
//   versionCode = major*10000 + minor*100 + patch   1.0.0 -> 10000
// 覆盖入口（CI tag 构建 / 本地临时验证）：
//   -Pscope.versionName=1.2.3 -Pscope.versionCode=10203
// 规则与发版流程见 docs/android/ci.md §4。
// ---------------------------------------------------------------------------
val versionPropsFile = rootProject.file("version.properties")
val versionProps = Properties().apply {
    if (versionPropsFile.isFile) versionPropsFile.inputStream().use { load(it) }
}
val semverPattern = Regex("""^(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$""")

fun derivedVersionCode(name: String): Int {
    val m = semverPattern.matchEntire(name.trim())
        ?: throw GradleException(
            "version.properties: version.name 必须是 major.minor.patch（当前 \"$name\"）",
        )
    val parts = m.destructured.toList().map(String::toInt)
    if (parts[1] > 99 || parts[2] > 99) {
        throw GradleException("version.properties: minor / patch 必须 <= 99，否则 versionCode 会串位")
    }
    return parts[0] * 10000 + parts[1] * 100 + parts[2]
}

val appVersionName: String =
    (findProperty("scope.versionName") as String?)?.trim()
        ?: versionProps.getProperty("version.name", "1.0.0").trim()
val appVersionCode: Int =
    (findProperty("scope.versionCode") as String?)?.toInt()
        ?: derivedVersionCode(appVersionName)

// ---------------------------------------------------------------------------
// 签名（计划书 §9.3）：android/keystore.properties，字段见 keystore.properties.example
//   - 存在且 storeFile 指向真实文件 -> signingConfigs.release
//   - 缺失 -> release 退回 debug 签名（本机 / PR 预检可装可验，不可发布）
//   - -Pscope.requireReleaseSigning=true -> 缺失即失败（CI 的 tag 构建）
// ---------------------------------------------------------------------------
val keystorePropsFile = rootProject.file("keystore.properties")
val keystoreProps = Properties().apply {
    if (keystorePropsFile.isFile) keystorePropsFile.inputStream().use { load(it) }
}
val releaseKeystore: File? = keystoreProps.getProperty("storeFile")
    ?.takeIf { it.isNotBlank() }
    ?.let { raw ->
        val f = File(raw)
        if (f.isAbsolute) f else rootProject.file(raw)
    }
val hasReleaseKeystore = releaseKeystore?.isFile == true
val requireReleaseSigning =
    (findProperty("scope.requireReleaseSigning") as String?)?.toBoolean() ?: false

if (requireReleaseSigning && !hasReleaseKeystore) {
    throw GradleException(
        "scope.requireReleaseSigning=true 但未找到可用的 release keystore。" +
            " 期望 ${keystorePropsFile.path} 的 storeFile 指向真实文件（见 keystore.properties.example）。",
    )
}

// R8 默认开（12 MB 体积门禁靠它）；排查混淆问题时 -Pscope.minify=false。
val minifyRelease = (findProperty("scope.minify") as String?)?.toBoolean() ?: true

logger.lifecycle(
    "SCOPE app: versionName=$appVersionName versionCode=$appVersionCode " +
        "signing=${if (hasReleaseKeystore) "keystore.properties" else "debug-fallback"} " +
        "minify=$minifyRelease",
)

android {
    namespace = "com.scope.scanner"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.scope.scanner"
        minSdk = 26
        targetSdk = 35

        // versionCode 由 version.properties 推导，不再手写（计划书 §9.5）
        versionCode = appVersionCode
        versionName = appVersionName

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        // 规格数据源（R1）：发布时注入，默认空 = 未配置。
        //   ./gradlew -Pscope.specBaseUrl=https://<host>/<repo> :app:assembleDebug
        // 空值时 App 显示「数据源未配置」并禁用检查更新，不会去请求占位 URL。
        val specBaseUrl = providers.gradleProperty("scope.specBaseUrl").orElse("").get()
        buildConfigField(
            "String",
            "SPEC_BASE_URL",
            "\"" + specBaseUrl.replace("\\", "\\\\").replace("\"", "\\\"") + "\"",
        )

        ndk {
            // 只发 arm64-v8a（计划书 §9.2；armv8 = ARMv8-A）
            abiFilters += "arm64-v8a"
        }
    }

    signingConfigs {
        if (hasReleaseKeystore) {
            create("release") {
                storeFile = releaseKeystore
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
                // minSdk 26：v1(JAR) 无用；v2/v3 必开；v4 只服务 adb 增量安装，发版不要
                enableV1Signing = false
                enableV2Signing = true
                enableV3Signing = true
                enableV4Signing = false
            }
        }

        // debug 兜底也要 v2/v3：AGP 对 minSdk 26 的 debug 签名默认只开到 v2，
        // PR 预检包会在「v2/v3 必须为 true」的断言上假失败（见 docs/android/ci.md §3.3）。
        getByName("debug") {
            enableV1Signing = false
            enableV2Signing = true
            enableV3Signing = true
            enableV4Signing = false
        }
    }

    buildTypes {
        debug {
            // 脚手架阶段不做 R8；体积门禁与签名只在 release 上验
        }
        release {
            isMinifyEnabled = minifyRelease
            isShrinkResources = minifyRelease
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            signingConfig = if (hasReleaseKeystore) {
                signingConfigs.getByName("release")
            } else {
                // debug 兜底：产物可 apksigner verify / 真机安装，但不可对外发布
                signingConfigs.getByName("debug")
            }
        }
    }

    // 注意：AGP 不允许 ndk.abiFilters 与 splits.abi 同时声明（会报
    // "Conflicting configuration ... in ndk abiFilters cannot be present when splits abi filters are set"）。
    // 本项目用 ndk.abiFilters 保证只打进 arm64-v8a；单 ABI 无需 splits，
    // 产物命名（SCOPE-Scanner-<versionName>-arm64-v8a.apk）由 CI 归档步骤完成（计划书 §9.2 / docs/android/ci.md §5）。

    packaging {
        jniLibs {
            useLegacyPackaging = false
        }
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }

    buildFeatures {
        compose = true
        // R1：Base URL 走 BuildConfig（gradle property 注入），不再硬编码占位地址。
        buildConfig = true
    }

    sourceSets {
        getByName("test") {
            // 主题单测直接读仓库唯一来源 design/tokens.json（挂 design/ 为测试资源根，
            // 不复制副本，避免测试与令牌漂移）。tokens.json 在 classpath 根。
            resources.srcDir(rootProject.file("../design"))
        }
    }

    testOptions {
        unitTests {
            // Robolectric 需要真实资源（manifest / 主题 / 字符串）才能在 JVM 上跑 Compose 导航测试
            isIncludeAndroidResources = true
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

// Room 的 schema 导出：迁移单测与 code review 都靠它，缺了只会在编译期 warning。
kapt {
    correctErrorTypes = true
    arguments {
        arg("room.schemaLocation", "${project.projectDir}/schemas")
    }
}

dependencies {
    // 基础
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)

    // Compose（版本由 BOM 统一）
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)

    // 导航（单 Activity 六屏，t14 使用）
    implementation(libs.androidx.navigation.compose)

    // 相机扫码（t12）：CameraX 预览 + ImageAnalysis；ML Kit bundled 解码（模型随 APK，
    // 不依赖 Google Play 服务，华为/鸿蒙可用）。不要换成 com.google.android.gms 的 unbundled 变体。
    implementation(libs.androidx.camera.core)
    implementation(libs.androidx.camera.camera2)
    implementation(libs.androidx.camera.lifecycle)
    implementation(libs.androidx.camera.view)
    implementation(libs.mlkit.barcode.scanning)

    // 相册解码兜底（t13）：ML Kit 解不出时回落 ZXing；纯 Java、无 native 依赖、体积约 0.5 MB
    implementation(libs.zxing.core)

    // 内置 WebView（t16）：WebViewFeature / WebViewCompat.addDocumentStartJavaScript（1.9+ 才有）
    implementation(libs.androidx.webkit)

    // 设置与扫码记录（t9）：DataStore Preferences + Room（schema 导出到 app/schemas）
    implementation(libs.androidx.datastore.preferences)
    implementation(libs.androidx.room.runtime)
    implementation(libs.androidx.room.ktx)
    kapt(libs.androidx.room.compiler)

    // 代理凭据（t26）：EncryptedSharedPreferences 用 Keystore 包住代理密码，明文不落盘
    implementation(libs.androidx.security.crypto)

    // 测试
    testImplementation(libs.junit)
    testImplementation(libs.org.json)
    // 六屏导航测试：Robolectric 在 JVM 上起 Compose 测试规则，CI 不需要模拟器（t14 / t18）
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.compose.ui.test.junit4)
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.test.junit)
    androidTestImplementation(libs.androidx.test.espresso.core)
    androidTestImplementation(libs.androidx.compose.ui.test.junit4)

    debugImplementation(libs.androidx.compose.ui.tooling)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
}
