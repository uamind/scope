package com.scope.scanner.profile

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 200 条 golden 向量对拍（计划书 §对拍策略）。
 *
 * 夹具 `app/src/test/resources/ua-golden.json` 由 `tools/gen_ua_golden.py` 用 Python
 * `build_ua()` 生成；这里用 Kotlin [UaCatalog] + [UaComposer] 逐条重建并逐字节比对。
 *
 * 随机段全部由向量里的 `session` 钉死，所以这里注入的 [SessionOnlyRandomSource] **一被调用就失败**：
 * 它同时证明「Kotlin 移植没有偷偷多出随机派生」。
 */
class UaGoldenTest {

    private fun goldenText(): String =
        javaClass.classLoader?.getResourceAsStream("ua-golden.json")
            ?.bufferedReader(Charsets.UTF_8)
            ?.use { it.readText() }
            ?: error("ua-golden.json 不在测试资源里（应在 app/src/test/resources/ 根）")

    private fun golden(): JSONObject = JSONObject(goldenText())

    @Test
    fun fixtureShapeMatchesContract() {
        val golden = golden()
        assertEquals(1, golden.getInt("schema_version"))
        assertEquals("tools/gen_ua_golden.py", golden.getString("generator"))
        val count = golden.getInt("count")
        assertEquals(200, count)
        val vectors = golden.getJSONArray("vectors")
        assertEquals(count, vectors.length())
        val dataVersion = golden.getString("data_version")
        val shellIds = HashSet<String>()
        for (index in 0 until vectors.length()) {
            val vector = vectors.getJSONObject(index)
            assertEquals("index 必须连续", index, vector.getInt("index"))
            assertEquals(dataVersion, vector.getString("data_version"))
            assertTrue(
                "第 $index 条 UA 必须以 Mozilla/5.0 开头",
                vector.getString("ua").startsWith("Mozilla/5.0 "),
            )
            shellIds.add(vector.getString("shell_id"))
        }
        assertEquals(
            "夹具必须覆盖 5 个 Android 壳",
            setOf(
                "browser.android",
                "webview.android",
                "wechat.android",
                "qq.android",
                "soul.android",
            ),
            shellIds,
        )
    }

    @Test
    fun replaysEveryVectorWithPinnedSession() {
        val catalog = UaCatalog.fromSnapshot(DirectorySpecSnapshot(seedSnapshotDir()))
        val composer = UaComposer(SessionOnlyRandomSource)
        val vectors = golden().getJSONArray("vectors")
        val failures = ArrayList<String>()
        var checked = 0
        for (index in 0 until vectors.length()) {
            val vector = vectors.getJSONObject(index)
            val shellId = vector.getString("shell_id")
            val modelId = vector.getString("model_id")
            val session = sessionOf(vector.getJSONObject("session"))
            val actual = try {
                catalog.build(
                    composer = composer,
                    shellId = shellId,
                    modelId = modelId,
                    variantIndex = vector.getInt("variant_index"),
                    versionKey = vector.getString("version_key"),
                    netType = vector.getString("net_type"),
                    session = session,
                )
            } catch (error: UaBuildException) {
                failures.add(
                    "[$index] $shellId $modelId 抛 ${error.code}: ${error.detail}",
                )
                continue
            }
            checked += 1
            val expected = vector.getString("ua")
            if (actual != expected) {
                failures.add(
                    "[$index] $shellId $modelId\n  期望：$expected\n  实际：$actual",
                )
            }
        }
        assertEquals("每条向量都必须真的合成过一次", vectors.length(), checked)
        assertTrue(
            "对拍失败 ${failures.size}/${vectors.length()} 条：\n" +
                failures.take(5).joinToString("\n"),
            failures.isEmpty(),
        )
    }

    @Test
    fun dataVersionMatchesShippedSnapshot() {
        val snapshot = DirectorySpecSnapshot(seedSnapshotDir())
        val catalog = UaCatalog.fromSnapshot(snapshot)
        val golden = golden()
        assertEquals(
            "夹具 data_version 必须跟随包快照一致",
            snapshot.dataVersion,
            golden.getString("data_version"),
        )
        assertEquals(
            "目录 data_version 必须来自快照 manifest",
            snapshot.dataVersion,
            catalog.dataVersion,
        )

        val vectors = golden.getJSONArray("vectors")
        for (index in 0 until vectors.length()) {
            val vector = vectors.getJSONObject(index)
            assertEquals(
                "第 $index 条向量的 data_version 与快照不一致（数据换了要重跑 tools/gen_ua_golden.py）",
                catalog.dataVersion,
                vector.getString("data_version"),
            )
            // model_id / shell_id / version_key 必须都能在快照里查到，否则 Kotlin 端根本消费不了这条向量。
            val model = catalog.model(vector.getString("model_id"))
            val shell = catalog.shell(vector.getString("shell_id"))
            val app = shell.textAt("app") ?: ""
            val platform = model.textAt("platform")?.takeIf { it.isNotEmpty() }
                ?: UaCatalog.ANDROID
            assertTrue(
                "第 $index 条的 version_key 不在 $app/$platform 池里",
                catalog.versionEntry(app, vector.getString("version_key"), platform) != null,
            )
        }
    }

    private fun sessionOf(node: JSONObject): UaSession = UaSession(
        variantId = node.optionalString("variant_id"),
        rev = node.optionalString("rev"),
        mmwebid = node.optionalString("mmwebid"),
        soulToken = node.optionalString("soul_token"),
        soulTime = node.optionalString("soul_time"),
    )

    private fun JSONObject.optionalString(key: String): String? =
        if (has(key) && !isNull(key)) getString(key) else null
}
