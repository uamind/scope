package com.scope.scanner.spec

/**
 * manifest 的 `data_version`（计划书 §4.3 / §4.4）。
 *
 * - 远端全量包：`2026.11.30.1`；种子包：`seed-2026.11.30.1`（§4.6 的生成器加前缀）。
 * - 比较按数字元组 `year.month.day.sequence` 逐段比：`2026.9.30.10` < `2026.11.1.1`，
 *   `2026.11.30.9` < `2026.11.30.10`。**不能用字符串比**——字符串序会把 `.10` 排到 `.9` 前面。
 * - 只有严格更新才算「有新数据」（§4.4）：相等不动，变旧不降级。
 * - `seed-` 前缀只是来源标记，不参与比较：远端 `2026.11.30.1` 相对种子
 *   `seed-2026.11.30.1` 的元组相等，因此不算更新（数字相同就是同一批数据）。
 */
class SpecDataVersion private constructor(
    /** 原始字符串（含 `seed-` 前缀），用于日志、快照目录名与 UI 展示。 */
    val value: String,
    val year: Int,
    val month: Int,
    val day: Int,
    /** 同一天内的第几版，从 1 开始。 */
    val sequence: Int,
    /** 是否来自随包种子（`seed-` 前缀）。 */
    val isSeed: Boolean,
) : Comparable<SpecDataVersion> {

    /** 四段数字元组，顺序即比较顺序。 */
    val parts: List<Int> get() = listOf(year, month, day, sequence)

    /** 逐段比较；段数不同的输入按缺省 0 补齐（当前契约固定四段，留着以防未来扩展）。 */
    override fun compareTo(other: SpecDataVersion): Int {
        val left = parts
        val right = other.parts
        val size = maxOf(left.size, right.size)
        for (index in 0 until size) {
            val a = left.getOrElse(index) { 0 }
            val b = right.getOrElse(index) { 0 }
            if (a != b) return a.compareTo(b)
        }
        return 0
    }

    /** 是否严格更新（§4.4：只有严格更新才触发下载）。 */
    fun isNewerThan(other: SpecDataVersion): Boolean = compareTo(other) > 0

    override fun equals(other: Any?): Boolean =
        this === other || (other is SpecDataVersion && isSeed == other.isSeed && parts == other.parts)

    override fun hashCode(): Int = 31 * parts.hashCode() + isSeed.hashCode()

    override fun toString(): String = value

    companion object {
        /** 种子包的版本前缀（`tools/build_spec_pack.py` 里 `data_version=f"seed-{...}"`）。 */
        const val SEED_PREFIX: String = "seed-"

        private val PATTERN = Regex("""^(\d{4})\.(\d{1,2})\.(\d{1,2})\.(\d+)$""")

        /**
         * 解析失败返回 null，由调用方决定是包成 manifest 错误还是走兜底；
         * 日期范围只做粗校验（月份 1–12、日 1–31），因为它是版本计数器而不是真实日期。
         */
        fun parseOrNull(raw: String): SpecDataVersion? {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) return null
            val isSeed = trimmed.startsWith(SEED_PREFIX)
            val numeric = if (isSeed) trimmed.substring(SEED_PREFIX.length) else trimmed
            val match = PATTERN.matchEntire(numeric) ?: return null
            val year = match.groupValues[1].toIntOrNull() ?: return null
            val month = match.groupValues[2].toIntOrNull() ?: return null
            val day = match.groupValues[3].toIntOrNull() ?: return null
            val sequence = match.groupValues[4].toIntOrNull() ?: return null
            if (year !in 2000..2999) return null
            if (month !in 1..12) return null
            if (day !in 1..31) return null
            if (sequence < 0) return null
            return SpecDataVersion(trimmed, year, month, day, sequence, isSeed)
        }

        /** 严格解析，非法即抛 [SpecManifestError.Invalid]。 */
        fun parse(raw: String): SpecDataVersion = parseOrNull(raw)
            ?: throw SpecManifestException.invalid(
                "data_version=\"$raw\" 不是 YYYY.MM.DD.N（种子包可带 seed- 前缀）",
            )
    }
}
