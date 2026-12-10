package com.scope.scanner.spec

/**
 * 一次「检查更新」的结局（计划书 §4.4 状态机）。
 *
 * 失败一律返回 [Failed] 而不是抛异常：调用方（设置页 / 冷启动检查）只按错误码
 * 决定提示与退避，不需要 try/catch，也不会因为一条坏数据把 App 打崩。
 */
sealed interface SpecUpdateOutcome {

    /** 新快照已激活；[previousDataVersion] 为 null 表示首次安装。 */
    data class Activated(
        val snapshot: FileSpecSnapshot,
        val previousDataVersion: String?,
        val downloadedFiles: Int,
        val reusedFiles: Int,
    ) : SpecUpdateOutcome

    /** 没有新数据（或当前已经是最新）。 */
    data class UpToDate(
        val snapshot: FileSpecSnapshot?,
        val reason: Reason,
    ) : SpecUpdateOutcome {

        enum class Reason {
            /** 服务端 304：ETag 没变。 */
            NOT_MODIFIED,

            /** 远端 data_version 不严格更新（同版本或更旧）：不降级。 */
            SAME_OR_OLDER_VERSION,

            /** 已经有当前快照（种子安装用：种子只在空目录时落地）。 */
            CURRENT_EXISTS,
        }
    }

    /** 失败；当前快照保持不动（§4.4「任何失败都不动当前快照」）。 */
    data class Failed(val error: SpecUpdateError) : SpecUpdateOutcome
}
