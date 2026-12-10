package com.scope.scanner.spec

import java.io.File
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/**
 * [SpecManifestParser] 的契约用例（计划书 §4.3 语义表 / §4.4 失败码）。
 *
 * 覆盖：真实种子包与真实全量包、未知 schema、版本前缀、缺字段、重复路径、
 * 路径逃逸、sha256 形状、platform/app/records 组合规则、counts/shards 交叉校验。
 */
class SpecManifestParserTest {

    // ---------------------------------------------------------------- 真实数据

    @Test
    fun parsesShippedSeedManifest() {
        val manifestFile = repoFile("android/app/src/main/assets/spec-seed/manifest.seed.json")
        assertTrue("缺少种子 manifest：${manifestFile.absolutePath}", manifestFile.isFile)

        val manifest = SpecManifestParser.parse(manifestFile.readBytes())

        assertEquals(1, manifest.schemaVersion)
        assertEquals("scope-device-specs", manifest.dataset)
        assertEquals(SpecManifest.Kind.SEED, manifest.kind)
        assertTrue(manifest.isSeed)
        assertEquals(SpecManifest.Channel.STABLE, manifest.channel)
        assertTrue("种子数据版本必须带 seed- 前缀", manifest.dataVersion.isSeed)
        assertTrue((manifest.generatedAt ?: "").isNotEmpty())
        assertEquals("tools/build_spec_pack.py", manifest.generator)
        assertEquals("SCOPE/kunkun", manifest.source?.repo)
        assertTrue((manifest.source?.commit ?: "").isNotEmpty())
        assertEquals(manifest.files.size, manifest.sha256ByPath.size)
        assertEquals(1, manifest.modelFiles().size)
        assertTrue("种子包不分片", manifest.shards.isEmpty())

        // 真实文件对账：字节数、sha256、records 都必须和磁盘上的 jsonl 一致（不钉死具体数据版本）。
        val shard = requireNotNull(manifest.file("models/android/seed.jsonl")) { "缺 models/android/seed.jsonl" }
        assertEquals(SpecManifest.FileKind.MODELS, shard.kind)
        assertEquals(SpecManifest.Platform.ANDROID, shard.platform)
        val shardFile = File(manifestFile.parentFile, "models/android/seed.jsonl")
        assertTrue("缺种子分片：${shardFile.absolutePath}", shardFile.isFile)
        assertEquals("bytes 必须等于真实文件长度", shardFile.length(), shard.bytes)
        assertEquals("sha256 必须等于真实文件摘要", sha256(shardFile), shard.sha256)
        assertEquals(
            "records 必须等于 jsonl 非空行数",
            shardFile.readLines().count { it.isNotBlank() },
            requireNotNull(shard.records),
        )

        assertEquals(shard.records, manifest.counts?.models)
        assertEquals(0, manifest.counts?.modelsIos)
        assertEquals(10000, manifest.minClient?.androidVersionCode)
        assertFalse("versionCode 等于门槛不算低", manifest.requiresNewerClient(10000))
        assertTrue(manifest.requiresNewerClient(9999))
        assertEquals(5, manifest.filesOf(SpecManifest.FileKind.SHELLS).size)
        assertEquals(5, manifest.filesOf(SpecManifest.FileKind.VERSIONS).size)
        assertEquals(3, manifest.filesOf(SpecManifest.FileKind.SCHEMA).size)
    }

    @Test
    fun parsesFullPackWhenPresent() {
        val manifestFile = repoFile("dist/spec-pack/manifest.json")
        assumeTrue("dist/spec-pack 未生成，跳过全量包用例", manifestFile.isFile)

        val manifest = SpecManifestParser.parse(manifestFile)

        assertEquals(SpecManifest.Kind.FULL, manifest.kind)
        assertFalse(manifest.isSeed)
        assertFalse(manifest.dataVersion.isSeed)
        assertTrue(manifest.modelFiles().isNotEmpty())
        assertEquals(16, manifest.shards["models_android"])
        assertEquals(manifest.modelFiles().size, manifest.shards["models_android"])
        assertTrue(manifest.filesOf(SpecManifest.FileKind.VERSIONS).isNotEmpty())

        // 每个条目都必须与真实文件对得上：字节数与 sha256 逐条实算。
        manifest.files.forEach { entry ->
            val dataFile = File(manifestFile.parentFile, entry.path)
            assertTrue("缺文件 ${entry.path}", dataFile.isFile)
            assertEquals("字节数不符：${entry.path}", dataFile.length(), entry.bytes)
            assertEquals("sha256 不符：${entry.path}", sha256(dataFile), entry.sha256)
        }

        // 解析器已做 counts 交叉校验；这里再断言关键几条，失败时定位更快。
        val androidRecords = manifest.modelFiles().sumOf { it.records ?: 0 }
        assertEquals(androidRecords, manifest.counts?.modelsAndroid)
        val iosRecords = manifest.modelFiles(SpecManifest.Platform.IOS).sumOf { it.records ?: 0 }
        assertEquals(iosRecords, manifest.counts?.modelsIos)
        assertEquals(manifest.filesOf(SpecManifest.FileKind.VERSIONS).size, manifest.counts?.versionPools)
    }

    // ---------------------------------------------------------------- 合法最小包

    @Test
    fun parsesManifestWithOnlyRequiredFields() {
        val sha = sha('a')
        val json = """
            {
              "schema_version": 1,
              "dataset": "scope-device-specs",
              "kind": "seed",
              "data_version": "seed-2026.11.30.1",
              "files": [
                {"path": "models/android/seed.jsonl", "kind": "models", "platform": "android",
                 "records": 24, "bytes": 47745, "sha256": "$sha"}
              ]
            }
        """.trimIndent()

        val manifest = SpecManifestParser.parse(json)

        assertEquals(SpecManifest.Kind.SEED, manifest.kind)
        assertEquals(SpecManifest.Channel.STABLE, manifest.channel)
        assertNull(manifest.source)
        assertNull(manifest.format)
        assertNull(manifest.counts)
        assertNull(manifest.minClient)
        assertTrue(manifest.shards.isEmpty())
        assertFalse("没有 min_client 就不拦", manifest.requiresNewerClient(1))
        assertEquals(1, manifest.files.size)
        assertEquals(1, manifest.sha256ByPath.size)
    }

    @Test
    fun defaultsChannelToStable() {
        val manifest = SpecManifestParser.parse(remove(validManifest(), "\"channel\": \"stable\","))

        assertEquals(SpecManifest.Channel.STABLE, manifest.channel)
    }

    @Test
    fun computesIncrementalDownloadsBySha256() {
        val manifest = SpecManifestParser.parse(validManifest())

        assertEquals(manifest.files.size, manifest.filesNeedingDownload(emptyMap()).size)
        assertTrue("sha256 全一致时无需下载", manifest.filesNeedingDownload(manifest.sha256ByPath).isEmpty())

        val partiallyStale = manifest.sha256ByPath + ("shells/wechat.json" to sha('f'))
        val pending = manifest.filesNeedingDownload(partiallyStale)

        assertEquals(1, pending.size)
        assertEquals("shells/wechat.json", pending.single().path)
    }

    @Test
    fun sha256MatchesIsCaseInsensitive() {
        val entry = SpecManifestParser.parse(validManifest()).file("models/android/00.jsonl")!!

        assertTrue(entry.sha256Matches(sha('a')))
        assertTrue(entry.sha256Matches(sha('a').uppercase()))
        assertFalse(entry.sha256Matches(sha('b')))
    }

    // ---------------------------------------------------------------- schema_version 守卫

    @Test
    fun rejectsUnknownSchemaVersion() {
        val error = assertThrows(SpecManifestException::class.java) {
            SpecManifestParser.parse(edit(validManifest(), "\"schema_version\": 1", "\"schema_version\": 2"))
        }

        assertEquals(SpecManifestError.VersionUnsupported, error.code)
        assertEquals("spec.version_unsupported", error.wire)
        assertTrue(error.issues.single().contains("schema_version=2"))
        assertTrue(error.issues.single().contains("上限"))
    }

    @Test
    fun parseResultReportsUnsupportedSchemaVersion() {
        val result = SpecManifestParser.parseResult(
            edit(validManifest(), "\"schema_version\": 1", "\"schema_version\": 9"),
        )

        assertTrue(result is SpecManifestResult.Failure)
        val failure = result as SpecManifestResult.Failure
        assertEquals(SpecManifestError.VersionUnsupported, failure.code)
        assertTrue(failure.message.contains("spec.version_unsupported"))
    }

    @Test
    fun rejectsMissingSchemaVersion() {
        assertInvalid(remove(validManifest(), "\"schema_version\": 1,"), "schema_version")
    }

    @Test
    fun rejectsSchemaVersionThatIsNotInteger() {
        assertInvalid(
            edit(validManifest(), "\"schema_version\": 1", "\"schema_version\": \"1\""),
            "schema_version",
        )
    }

    // ---------------------------------------------------------------- 顶层必填字段

    @Test
    fun rejectsMissingDataset() {
        assertInvalid(remove(validManifest(), "\"dataset\": \"scope-device-specs\","), "dataset")
    }

    @Test
    fun rejectsWrongDataset() {
        assertInvalid(
            edit(validManifest(), "\"scope-device-specs\"", "\"someone-else-specs\""),
            "dataset",
        )
    }

    @Test
    fun rejectsMissingDataVersion() {
        assertInvalid(remove(validManifest(), "\"data_version\": \"2026.11.30.1\","), "data_version")
    }

    @Test
    fun rejectsMalformedDataVersion() {
        assertInvalid(
            edit(validManifest(), "\"2026.11.30.1\"", "\"2026.11.30\""),
            "data_version",
        )
    }

    @Test
    fun rejectsKindAndDataVersionPrefixMismatch() {
        assertInvalid(
            edit(validManifest(), "\"2026.11.30.1\"", "\"seed-2026.11.30.1\""),
            "seed-",
        )

        val seedWithoutPrefix = edit(validManifest(), "\"kind\": \"full\"", "\"kind\": \"seed\"")
        assertInvalid(seedWithoutPrefix, "seed-")
    }

    @Test
    fun rejectsUnknownKind() {
        assertInvalid(edit(validManifest(), "\"kind\": \"full\"", "\"kind\": \"delta\""), "kind")
    }

    @Test
    fun rejectsUnknownChannel() {
        assertInvalid(
            edit(validManifest(), "\"channel\": \"stable\"", "\"channel\": \"nightly\""),
            "channel",
        )
    }

    // ---------------------------------------------------------------- files 数组与条目

    @Test
    fun rejectsMissingFiles() {
        assertInvalid(edit(validManifest(), "\"files\": [", "\"filesX\": ["), "files")
    }

    @Test
    fun rejectsFilesThatAreNotArray() {
        assertInvalid(minimalManifest("{}"), "files")
    }

    @Test
    fun rejectsEmptyFiles() {
        assertInvalid(minimalManifest("[]"), "files")
    }

    @Test
    fun rejectsDuplicatePath() {
        assertInvalid(
            edit(validManifest(), "\"models/ios/all.jsonl\"", "\"models/android/00.jsonl\""),
            "重复",
        )
    }

    @Test
    fun rejectsMissingFilePath() {
        assertInvalid(remove(validManifest(), "\"path\": \"models/ios/all.jsonl\", "), "files[1].path")
    }

    @Test
    fun rejectsPathsOutsideThePack() {
        assertInvalid(
            edit(validManifest(), "\"models/android/00.jsonl\"", "\"/models/android/00.jsonl\""),
            "相对 POSIX",
        )
        assertInvalid(
            edit(validManifest(), "\"models/android/00.jsonl\"", "\"models/../android/00.jsonl\""),
            "相对 POSIX",
        )
    }

    @Test
    fun rejectsMalformedSha256() {
        assertInvalid(edit(validManifest(), sha('b'), "abc"), "sha256")
    }

    @Test
    fun rejectsModelsEntryWithoutPlatform() {
        assertInvalid(remove(validManifest(), "\"platform\": \"android\", "), "platform")
    }

    @Test
    fun rejectsModelsEntryWithoutRecords() {
        assertInvalid(remove(validManifest(), "\"records\": 34, "), "records")
    }

    @Test
    fun rejectsShellEntryWithoutApp() {
        assertInvalid(remove(validManifest(), "\"app\": \"wechat\", "), "app")
    }

    @Test
    fun rejectsSchemaEntryWithRecords() {
        assertInvalid(
            edit(validManifest(), "\"kind\": \"schema\", ", "\"kind\": \"schema\", \"records\": 1, "),
            "records",
        )
    }

    // ---------------------------------------------------------------- 交叉校验

    @Test
    fun rejectsCountsThatDisagreeWithFiles() {
        assertInvalid(edit(validManifest(), "\"models\": 55", "\"models\": 56"), "counts.models")
    }

    @Test
    fun rejectsShardsThatDisagreeWithFiles() {
        assertInvalid(
            edit(validManifest(), "\"shards\": {\"models_android\": 1}", "\"shards\": {\"models_android\": 2}"),
            "shards.models_android",
        )
    }

    @Test
    fun reportsEveryIssueInOnePass() {
        val broken = remove(
            remove(validManifest(), "\"dataset\": \"scope-device-specs\","),
            "\"records\": 34, ",
        )
        val error = assertThrows(SpecManifestException::class.java) { SpecManifestParser.parse(broken) }

        assertEquals(SpecManifestError.Invalid, error.code)
        assertTrue("应一次报出多条问题，实际：${error.issues}", error.issues.size >= 2)
        assertTrue(error.issues.any { it.contains("dataset") })
        assertTrue(error.issues.any { it.contains("records") })
    }

    @Test
    fun rejectsInvalidJsonAndNonObjectRoot() {
        assertInvalid("{", "JSON")
        assertInvalid("[]", "JSON 对象")
    }

    // ---------------------------------------------------------------- 夹具与工具

    private fun assertInvalid(json: String, needle: String) {
        val error = assertThrows(SpecManifestException::class.java) { SpecManifestParser.parse(json) }
        assertEquals(SpecManifestError.Invalid, error.code)
        assertTrue("${error.message} 应包含 $needle", error.issues.any { it.contains(needle) })
    }

    private fun minimalManifest(filesLiteral: String): String = """
        {
          "schema_version": 1,
          "dataset": "scope-device-specs",
          "kind": "full",
          "channel": "stable",
          "data_version": "2026.11.30.1",
          "files": $filesLiteral
        }
    """.trimIndent()

    private fun validManifest(): String {
        val shaA = sha('a')
        val shaB = sha('b')
        val shaC = sha('c')
        val shaD = sha('d')
        val shaE = sha('e')
        return """
            {
              "schema_version": 1,
              "dataset": "scope-device-specs",
              "kind": "full",
              "channel": "stable",
              "data_version": "2026.11.30.1",
              "generated_at": "2026-11-30T09:37:29+08:00",
              "generator": "tools/build_spec_pack.py",
              "source": {"repo": "SCOPE/kunkun", "commit": "33a8b44"},
              "format": {"models": "jsonl", "shells": "json", "versions": "json", "compression": "none"},
              "hash": "sha256-of-raw-bytes",
              "counts": {
                "models": 55,
                "variants": 60,
                "models_android": 34,
                "models_ios": 21,
                "variants_android": 40,
                "variants_ios": 20,
                "shells": 2,
                "version_pools": 1
              },
              "shards": {"models_android": 1},
              "min_client": {"android_version_code": 10000, "desktop_version": "3.0.0"},
              "files": [
                {"path": "models/android/00.jsonl", "kind": "models", "platform": "android", "records": 34, "bytes": 56855, "sha256": "$shaA"},
                {"path": "models/ios/all.jsonl", "kind": "models", "platform": "ios", "records": 21, "bytes": 49736, "sha256": "$shaB"},
                {"path": "shells/wechat.json", "kind": "shells", "app": "wechat", "records": 2, "bytes": 10775, "sha256": "$shaC"},
                {"path": "versions/wechat.json", "kind": "versions", "app": "wechat", "records": 4, "bytes": 3091, "sha256": "$shaD"},
                {"path": "schema/model.schema.json", "kind": "schema", "bytes": 11262, "sha256": "$shaE"}
              ]
            }
        """.trimIndent()
    }

    /** 只替换第一处，找不到直接失败——避免「改错夹具导致用例假绿」。 */
    private fun edit(text: String, old: String, new: String): String {
        val index = text.indexOf(old)
        require(index >= 0) { "夹具里找不到片段：$old" }
        return text.substring(0, index) + new + text.substring(index + old.length)
    }

    private fun remove(text: String, fragment: String): String = edit(text, fragment, "")

    private fun sha(fill: Char): String = fill.toString().repeat(64)

    /** 从当前工作目录向上找仓库根，避免依赖 Gradle 的 test workingDir 约定。 */
    private fun repoFile(relative: String): File {
        var current: File? = File(".").absoluteFile
        while (current != null) {
            val candidate = File(current, relative)
            if (candidate.isFile) return candidate
            current = current.parentFile
        }
        return File(relative).absoluteFile
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val read = input.read(buffer)
                if (read < 0) break
                digest.update(buffer, 0, read)
            }
        }
        return digest.digest().joinToString("") { byte -> "%02x".format(byte.toInt() and 0xFF) }
    }
}
