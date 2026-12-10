// 根构建脚本：只声明插件版本，不 apply（各模块自行 apply）。
// 版本统一来自 gradle/libs.versions.toml；工具链矩阵见 docs/android/toolchain.md。
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.kotlin.android) apply false
    alias(libs.plugins.kotlin.compose) apply false
}
