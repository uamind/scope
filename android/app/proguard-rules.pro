# SCOPE Scanner R8 规则（release 已开 minify + shrinkResources，见 app/build.gradle.kts）
# 原则：只加「反射 / 序列化 / JNI」必需项，不要用 -dontobfuscate 图省事。
# R8 的 mapping.txt 由 CI 作为 artifact 归档（.github/workflows/android.yml）。

# 崩溃栈可读：保留行号与源文件名（几十 KB 的代价，换线上定位能力）
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile

# Kotlin 元数据 / 注解：Room、kotlinx.serialization、反射读 data class 字段都要
-keepattributes *Annotation*,InnerClasses,Signature,Exceptions,EnclosingMethod

# 本应用契约类型（spec/profile/scan/browser/data）保持类名：
# 与规格 JSON 字段、WebView 注入脚本、UA 对拍 golden 一一对应，混淆后线上无法对照
-keepnames class com.scope.scanner.** { *; }

# 下游模块（t9 DataStore/Room、t12/t13 CameraX + ML Kit、t16 WebView）接入后如报
# NoSuchFieldError / ClassNotFoundException，在此追加对应的 keep 规则，不要关掉 minify。
