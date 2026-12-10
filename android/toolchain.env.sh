#!/usr/bin/env bash
# Pin the SCOPE Android toolchain for this workstation.
#
#   source android/toolchain.env.sh
#   cd android && ./gradlew --version
#
# Override any value before sourcing, e.g. JAVA_HOME_17=/path/to/jdk17.
# The wrapper itself is pinned to Gradle 8.14.3 (gradle/wrapper/gradle-wrapper.properties);
# the system Gradle 9.x is never used.

_scope_jdk17="${JAVA_HOME_17:-/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home}"
_scope_sdk="${ANDROID_HOME:-/opt/homebrew/share/android-commandlinetools}"

if [ ! -x "${_scope_jdk17}/bin/java" ]; then
  echo "toolchain.env.sh: JDK 17 not found at ${_scope_jdk17}" >&2
  echo "  install with: brew install openjdk@17" >&2
  return 1 2>/dev/null || exit 1
fi
if [ ! -d "${_scope_sdk}/platforms/android-35" ]; then
  echo "toolchain.env.sh: Android SDK 35 not found at ${_scope_sdk}" >&2
  echo "  install with: sdkmanager \"platforms;android-35\" \"build-tools;35.0.0\" \"platform-tools\"" >&2
  return 1 2>/dev/null || exit 1
fi

export JAVA_HOME="${_scope_jdk17}"
export ANDROID_HOME="${_scope_sdk}"
export ANDROID_SDK_ROOT="${ANDROID_HOME}"
case ":${PATH}:" in
  *":${JAVA_HOME}/bin:"*) ;;
  *) export PATH="${JAVA_HOME}/bin:${PATH}" ;;
esac
case ":${PATH}:" in
  *":${ANDROID_HOME}/platform-tools:"*) ;;
  *) export PATH="${ANDROID_HOME}/platform-tools:${PATH}" ;;
esac

echo "SCOPE Android toolchain: JAVA_HOME=${JAVA_HOME}"
echo "SCOPE Android toolchain: ANDROID_HOME=${ANDROID_HOME}"
