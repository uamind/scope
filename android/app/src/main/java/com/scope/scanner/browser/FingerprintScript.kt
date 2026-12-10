package com.scope.scanner.browser

/**
 * document-start 注入脚本生成器（计划书 §6.2）。
 *
 * 规矩（都有单测）：
 * 1. **只覆写 getter**：用 `Object.defineProperty` 改写已有属性，绝不新增不存在的对象
 *    （`navigator.connection` 不存在就不注入网络字段）；
 * 2. **每块单独 try/catch**：任何一块被页面或内核拒绝都不影响其余字段，更不影响页面本身
 *    （计划书风险 R6：注入不能把落地页搞白屏）；
 * 3. **确定性**：同一 [Fingerprint] 两次生成逐字节一致，随机源不参与（Canvas 噪声用固定种子）；
 * 4. **幂等**：脚本头部用不可枚举的 `__scopeFp` 标记，重复注入直接返回。
 *
 * 生成物是纯字符串，可在 JVM 单测里断言，不需要 Robolectric。
 */
object FingerprintScript {

    /** 注入脚本在页面里留下的标记名（不可枚举，降低被站点评测的概率）。 */
    const val MARKER: String = "__scopeFp"

    /**
     * 生成完整脚本（含外层 IIFE）。
     *
     * 输出示例（节选）：`(function(){try{...f(navigator,'userAgent','Mozilla/5.0 ...')...}catch(e){}})();`
     */
    fun build(fingerprint: Fingerprint): String = buildString {
        append("(function(){try{")
        // 幂等标记：不可枚举，避免被 for...in 枚举出来
        append("if(window.")
        append(MARKER)
        append("){return;}")
        append("try{Object.defineProperty(window,'")
        append(MARKER)
        append("',{value:1,enumerable:false,configurable:false});}catch(e){}")
        // 小工具：安全地定义 getter
        append("var f=function(o,k,v){try{Object.defineProperty(o,k,{get:function(){return v;},")
        append("configurable:true,enumerable:true});}catch(e){}};")

        appendNavigator(this, fingerprint)
        appendScreen(this, fingerprint)
        appendDevicePixelRatio(this, fingerprint)
        appendTimeZone(this, fingerprint)
        appendWebGl(this, fingerprint)
        appendConnection(this, fingerprint)
        appendCanvasNoise(this, fingerprint)

        append("}catch(e){}})();")
    }

    /** `navigator.*`：UA / appVersion / platform / 并发 / 内存 / 触摸点。 */
    private fun appendNavigator(sb: StringBuilder, f: Fingerprint) {
        sb.append("try{")
        sb.append("f(navigator,'userAgent',").append(literal(f.userAgent)).append(");")
        sb.append("f(navigator,'appVersion',").append(literal(appVersionOf(f.userAgent))).append(");")
        sb.append("f(navigator,'platform',").append(literal(f.platform)).append(");")
        sb.append("f(navigator,'hardwareConcurrency',").append(f.hardwareConcurrency).append(");")
        sb.append("f(navigator,'deviceMemory',").append(f.deviceMemory).append(");")
        sb.append("f(navigator,'maxTouchPoints',").append(f.maxTouchPoints).append(");")
        sb.append("}catch(e){}")
    }

    /** `screen.width/height/availWidth/availHeight`：规范没有屏参时整块跳过。 */
    private fun appendScreen(sb: StringBuilder, f: Fingerprint) {
        val width = f.screenWidth ?: return
        val height = f.screenHeight ?: return
        sb.append("try{if(window.screen){")
        sb.append("f(screen,'width',").append(width).append(");")
        sb.append("f(screen,'height',").append(height).append(");")
        sb.append("f(screen,'availWidth',").append(f.availWidth ?: width).append(");")
        sb.append("f(screen,'availHeight',").append(f.availHeight ?: height).append(");")
        sb.append("}}catch(e){}")
    }

    /** `window.devicePixelRatio`：与 screen 同源自洽。 */
    private fun appendDevicePixelRatio(sb: StringBuilder, f: Fingerprint) {
        val dpr = f.devicePixelRatio ?: return
        sb.append("try{f(window,'devicePixelRatio',").append(dpr).append(");}catch(e){}")
    }

    /** 时区：`Intl.resolvedOptions().timeZone` + `Date#getTimezoneOffset` 必须一致。 */
    private fun appendTimeZone(sb: StringBuilder, f: Fingerprint) {
        sb.append("try{")
        sb.append("var ro=Intl.DateTimeFormat.prototype.resolvedOptions;")
        sb.append("Intl.DateTimeFormat.prototype.resolvedOptions=function(){")
        sb.append("var o=ro.apply(this,arguments);try{o.timeZone=").append(literal(f.timeZone))
            .append(";}catch(e){}return o;};")
        sb.append("Date.prototype.getTimezoneOffset=function(){return ")
            .append(f.timeZoneOffsetMinutes).append(";};")
        sb.append("}catch(e){}")
    }

    /** WebGL `UNMASKED_VENDOR/RENDERER`（37445/37446）与 `MAX_TEXTURE_SIZE`（3379）。 */
    private fun appendWebGl(sb: StringBuilder, f: Fingerprint) {
        val vendor = f.webglVendor
        val renderer = f.webglRenderer
        val maxTexture = f.maxTextureSize
        if (vendor == null && renderer == null && maxTexture == null) return
        sb.append("try{")
        sb.append("var gp=function(p){if(!p)return;var o=p.getParameter;")
        sb.append("if(!o||o.").append(MARKER).append(")return;")
        sb.append("var w=function(n){try{")
        if (vendor != null) sb.append("if(n===37445)return ").append(literal(vendor)).append(";")
        if (renderer != null) sb.append("if(n===37446)return ").append(literal(renderer)).append(";")
        if (maxTexture != null) sb.append("if(n===3379)return ").append(maxTexture).append(";")
        sb.append("}catch(e){}return o.apply(this,arguments);};")
        sb.append("w.").append(MARKER).append("=1;p.getParameter=w;};")
        sb.append("gp(window.WebGLRenderingContext&&WebGLRenderingContext.prototype);")
        sb.append("gp(window.WebGL2RenderingContext&&WebGL2RenderingContext.prototype);")
        sb.append("}catch(e){}")
    }

    /** `navigator.connection`：对象不存在就不注入（不新增不存在的对象）。 */
    private fun appendConnection(sb: StringBuilder, f: Fingerprint) {
        val type = f.connectionType ?: return
        val effective = f.effectiveType ?: return
        sb.append("try{var c=navigator.connection;if(c){")
        sb.append("f(c,'type',").append(literal(type)).append(");")
        sb.append("f(c,'effectiveType',").append(literal(effective)).append(");")
        sb.append("}}catch(e){}")
    }

    /** Canvas 噪声：固定种子、只动 1 个像素，稳定可回归（计划书 §6.2）。 */
    private fun appendCanvasNoise(sb: StringBuilder, f: Fingerprint) {
        sb.append("try{var g=CanvasRenderingContext2D.prototype.getImageData;")
        sb.append("if(g&&!g.").append(MARKER).append("){")
        sb.append("var w=function(){var d=g.apply(this,arguments);try{")
        sb.append("var c=Math.floor(d.data.length/4),s=").append(f.canvasNoiseSeed).append(";")
        sb.append("if(c>0){var i=(s%c)*4;d.data[i]=(d.data[i]+(s&3))&255;}")
        sb.append("}catch(e){}return d;};")
        sb.append("w.").append(MARKER).append("=1;CanvasRenderingContext2D.prototype.getImageData=w;")
        sb.append("}}catch(e){}")
    }

    /**
     * `navigator.appVersion`：Chrome 返回 UA 去掉 `Mozilla/` 前缀后的部分，必须同源，
     * 否则站点用 `appVersion` 与 `userAgent` 互相校验时会发现矛盾。
     */
    fun appVersionOf(userAgent: String): String =
        if (userAgent.startsWith("Mozilla/")) userAgent.removePrefix("Mozilla/") else userAgent

    /**
     * JS 单引号字符串字面量。转义 `\\` / `'` / 换行 / `</`（防内联脚本提前闭合）
     * 以及 U+2028/U+2029（老引擎里会被当换行）。
     */
    internal fun literal(value: String): String = buildString {
        append('\'')
        for (ch in value) {
            when (ch) {
                '\\' -> append("\\\\")
                '\'' -> append("\\'")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                '\u2028' -> append("\\u2028")
                '\u2029' -> append("\\u2029")
                else -> append(ch)
            }
        }
        append('\'')
    }.replace("</", "<\\/")
}
