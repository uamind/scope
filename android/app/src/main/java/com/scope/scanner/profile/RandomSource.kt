package com.scope.scanner.profile

import java.security.SecureRandom
import java.util.Random

/**
 * UA 合成用的可注入随机源（计划书 §「对拍策略」）。
 *
 * 生产走 [DefaultRandomSource]（[SecureRandom]）；单测注入固定序列，或由 [UaSession] 直接
 * 覆盖随机段。**默认实现不参与对拍**：`ua-golden.json` 的每条向量都用 session 钉死了
 * REV / MMWEBID / Soul token / Soul time，Kotlin 侧在这些场景下不应调用本接口。
 *
 * 与 `random.Random` 的对应：`randbytes(n)` → [nextBytes]，`randrange(a, b)` → [nextLong]，
 * `randint(a, b)` → [nextInt]（含端点），`random()` → [nextDouble]。
 */
/** `java.util.Random` 上的 nextLong 实现（Android API 26 没有 `Random.nextLong(bound)`）。 */
private fun javaRandomLongIn(
    random: Random,
    fromInclusive: Long,
    untilExclusive: Long,
): Long {
    val bound = untilExclusive - fromInclusive
    val drawn = random.nextLong()
    val magnitude = when {
        drawn == Long.MIN_VALUE -> 0L
        drawn < 0L -> -drawn
        else -> drawn
    }
    return fromInclusive + magnitude % bound
}

interface RandomSource {

    /** `randbytes(n)`：n 字节均匀随机。 */
    fun nextBytes(size: Int): ByteArray

    /** `random()`：`[0.0, 1.0)`，用于加权抽样。 */
    fun nextDouble(): Double

    /** `randrange(from, until)`：左闭右开。 */
    fun nextLong(fromInclusive: Long, untilExclusive: Long): Long

    /** `randint(from, until)`：**两端都含**，与 Python 语义一致。 */
    fun nextInt(fromInclusive: Int, untilExclusive: Int): Int {
        require(untilExclusive > fromInclusive) {
            "nextInt 的上界必须大于下界：[$fromInclusive, $untilExclusive)"
        }
        val span = (untilExclusive - fromInclusive).toLong()
        return fromInclusive + nextLong(0L, span).toInt()
    }
}

/** 生产默认随机源：`SecureRandom`（线程安全）。 */
object DefaultRandomSource : RandomSource {

    private val random = SecureRandom()

    override fun nextBytes(size: Int): ByteArray {
        require(size >= 0) { "nextBytes 的字节数必须非负：$size" }
        return ByteArray(size).also { random.nextBytes(it) }
    }

    override fun nextDouble(): Double = random.nextDouble()

    override fun nextLong(fromInclusive: Long, untilExclusive: Long): Long {
        require(untilExclusive > fromInclusive) {
            "nextLong 的上界必须大于下界：[$fromInclusive, $untilExclusive)"
        }
        return javaRandomLongIn(random, fromInclusive, untilExclusive)
    }
}

/**
 * 固定种子的随机源：调试与单测复现用（`java.util.Random`，非密码学强度）。
 *
 * 与 Python 的 MT19937 输出**不保证逐位相同**——对拍不比对随机数发生器本身（计划书 §「对拍策略」）。
 */
class SeededRandomSource(seed: Long) : RandomSource {

    private val random = Random(seed)

    override fun nextBytes(size: Int): ByteArray {
        require(size >= 0) { "nextBytes 的字节数必须非负：$size" }
        return ByteArray(size).also { random.nextBytes(it) }
    }

    override fun nextDouble(): Double = random.nextDouble()

    override fun nextLong(fromInclusive: Long, untilExclusive: Long): Long {
        require(untilExclusive > fromInclusive) {
            "nextLong 的上界必须大于下界：[$fromInclusive, $untilExclusive)"
        }
        return javaRandomLongIn(random, fromInclusive, untilExclusive)
    }

    override fun nextInt(fromInclusive: Int, untilExclusive: Int): Int {
        require(untilExclusive > fromInclusive) {
            "nextInt 的上界必须大于下界：[$fromInclusive, $untilExclusive)"
        }
        return fromInclusive + random.nextInt(untilExclusive - fromInclusive)
    }
}
