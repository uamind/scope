package com.scope.scanner.spec

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [SpecDataVersion]：`YYYY.MM.DD.N` 元组比较（计划书 §4.3 / §4.4）。
 * 重点是「按数字比、不按字符串比」与「`seed-` 前缀不参与比较」。
 */
class SpecDataVersionTest {

    @Test
    fun parsesRemoteAndSeedVersions() {
        val remote = SpecDataVersion.parse("2026.11.30.1")
        assertEquals("2026.11.30.1", remote.value)
        assertEquals(listOf(2026, 11, 30, 1), remote.parts)
        assertFalse(remote.isSeed)

        val seed = SpecDataVersion.parse("seed-2026.11.30.1")
        assertEquals("seed-2026.11.30.1", seed.value)
        assertTrue(seed.isSeed)
        assertEquals(remote.parts, seed.parts)
        assertEquals("seed-2026.11.30.1", seed.toString())
    }

    @Test
    fun ordersTuplesNumerically() {
        val ordered = listOf(
            SpecDataVersion.parse("2026.11.30.1"),
            SpecDataVersion.parse("2026.11.30.2"),
            SpecDataVersion.parse("2026.11.30.9"),
            SpecDataVersion.parse("2026.11.30.10"),
            SpecDataVersion.parse("2026.12.01.1"),
        )
        ordered.zipWithNext().forEach { (left, right) ->
            assertTrue("${left.value} 应早于 ${right.value}", right.isNewerThan(left))
            assertFalse("${left.value} 相对 ${right.value} 不算更新", left.isNewerThan(right))
            assertTrue(left.compareTo(right) < 0)
            assertTrue(right.compareTo(left) > 0)
        }
    }

    @Test
    fun comparesAcrossMonthsByNumberNotString() {
        // 字符串序会把 "2026.9.30.10" 排到 "2026.11.1.1" 后面，元组比较不会。
        val september = SpecDataVersion.parse("2026.9.30.10")
        val november = SpecDataVersion.parse("2026.11.1.1")
        assertFalse(september.isNewerThan(november))
        assertTrue(november.isNewerThan(september))
    }

    @Test
    fun sequenceIsNotComparedLexicographically() {
        val nine = SpecDataVersion.parse("2026.11.30.9")
        val ten = SpecDataVersion.parse("2026.11.30.10")
        assertTrue("「.10 应比 .9 新」：字符串比较会得出相反结论", ten.isNewerThan(nine))
        assertEquals(10, ten.sequence)
    }

    @Test
    fun equalVersionsAreNotUpdates() {
        val left = SpecDataVersion.parse("2026.11.30.1")
        val right = SpecDataVersion.parse("2026.11.30.1")
        assertEquals(left, right)
        assertEquals(left.hashCode(), right.hashCode())
        assertEquals(0, left.compareTo(right))
        assertFalse(left.isNewerThan(right))
    }

    @Test
    fun seedPrefixDoesNotParticipateInComparison() {
        val seed = SpecDataVersion.parse("seed-2026.11.30.1")
        val remote = SpecDataVersion.parse("2026.11.30.1")
        assertEquals(0, seed.compareTo(remote))
        assertFalse(remote.isNewerThan(seed))
        assertFalse(seed.isNewerThan(remote))
        assertNotEquals(seed, remote)
    }

    @Test
    fun rejectsMalformedVersions() {
        val malformed = listOf(
            "",
            "2026.11.30",
            "2026.11.30.1.2",
            "2026.13.01.1",
            "2026.11.32.1",
            "2026.11.30.-1",
            "seed-",
            "seed-2026.11.30",
            "v2026.11.30.1",
            "2026.11.30.x",
        )
        malformed.forEach { raw ->
            assertNull("应拒绝 ${raw}", SpecDataVersion.parseOrNull(raw))
        }
    }

    @Test
    fun parseThrowsManifestErrorForInvalidInput() {
        val error = assertThrows(SpecManifestException::class.java) {
            SpecDataVersion.parse("2026.11.30")
        }
        assertEquals(SpecManifestError.Invalid, error.code)
        assertEquals("spec.manifest_invalid", error.wire)
        assertTrue(error.issues.single().contains("data_version"))
    }
}
