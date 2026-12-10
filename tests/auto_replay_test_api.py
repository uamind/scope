from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI()


@app.get("/", response_class=HTMLResponse)
async def get_index():
    html_content = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Playwright 自动化测试监控页面</title>
        <style>
            body {
                display: flex; flex-direction: column; align-items: center; justify-content: center;
                height: 100vh; background-color: #f4f7f6; margin: 0; font-family: sans-serif;
            }
            .captcha-container {
                background: white; padding: 40px; border-radius: 12px;
                box-shadow: 0 10px 25px rgba(0,0,0,0.1); text-align: center;
                z-index: 10;
            }
            canvas { border: 2px solid #eee; border-radius: 4px; vertical-align: middle; cursor: pointer; }
            input { padding: 12px; width: 160px; font-size: 18px; border: 2px solid #ddd; border-radius: 6px; outline: none; }
            input:focus { border-color: #e91e63; }

            /* 操作日志显示区域 */
            #monitor-panel {
                position: fixed; bottom: 20px; left: 20px; right: 20px; height: 150px;
                background: #222; color: #0f0; padding: 15px; border-radius: 8px;
                font-family: 'Courier New', Courier, monospace; font-size: 14px;
                overflow-y: auto; box-shadow: 0 -5px 15px rgba(0,0,0,0.3); opacity: 0.9;
            }
            .log-entry { margin: 3px 0; border-bottom: 1px solid #333; padding-bottom: 2px; }
            .log-click { color: #ffeb3b; }   /* 点击显示黄色 */
            .log-key { color: #03a9f4; }     /* 按键显示蓝色 */

            /* 鼠标轨迹点 */
            .trail {
                position: absolute; width: 6px; height: 6px; background: rgba(255, 0, 0, 0.6);
                border-radius: 50%; pointer-events: none; z-index: 9999;
            }
        </style>
    </head>
    <body>

    <div class="captcha-container">
        <h2 style="color: #333; margin-top: 0;">Playwright 测试靶场</h2>
        <p style="color: #666;">请点击输入框并输入验证码</p>
        <div style="margin-bottom: 20px; display: flex; gap: 10px; align-items: center; justify-content: center;">
            <input type="text" id="captcha-input" placeholder="等待输入...">
            <canvas id="captcha-canvas" width="120" height="50"></canvas>
        </div>
        <button id="submit-btn" style="padding: 10px 25px; cursor: pointer; background: #e91e63; color: white; border: none; border-radius: 4px;">提交验证</button>
    </div>

    <div id="monitor-panel">
        <div style="color: #aaa; border-bottom: 1px solid #444; margin-bottom: 10px;">[ 系统状态: 等待操作信号... ]</div>
        <div id="log-content"></div>
    </div>

    <script>
        const logContent = document.getElementById('log-content');
        const captchaInput = document.getElementById('captcha-input');

        // 向面板添加日志的函数
        function addLog(msg, typeClass) {
            const entry = document.createElement('div');
            const now = new Date().toLocaleTimeString();
            entry.className = `log-entry ${typeClass}`;
            entry.innerHTML = `<span>[${now}]</span> ${msg}`;
            logContent.prepend(entry); // 最新的显示在最上面
        }

        // 1. 监控鼠标点击
        document.addEventListener('mousedown', (e) => {
            const targetName = e.target.tagName + (e.target.id ? `#${e.target.id}` : "");
            addLog(`鼠标点击: 坐标(${e.pageX}, ${e.pageY}) | 目标: ${targetName}`, 'log-click');
        });

        // 2. 监控键盘输入
        document.addEventListener('keydown', (e) => {
            addLog(`键盘按下: 键名 "${e.key}" | 编码 "${e.code}"`, 'log-key');
        });

        // 3. 绘制鼠标轨迹
        document.addEventListener('mousemove', (e) => {
            const dot = document.createElement('div');
            dot.className = 'trail';
            dot.style.left = e.pageX + 'px';
            dot.style.top = e.pageY + 'px';
            document.body.appendChild(dot);
            setTimeout(() => dot.remove(), 600);
        });

        // 4. 验证码生成逻辑 (Canvas)
        const canvas = document.getElementById('captcha-canvas');
        const ctx = canvas.getContext('2d');
        let currentCode = "";

        function drawCaptcha() {
            currentCode = Math.floor(1000 + Math.random() * 9000).toString();
            ctx.fillStyle = "#f9f9f9";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.font = "bold 28px Courier";
            ctx.fillStyle = "#333";
            ctx.fillText(currentCode, 25, 35);
            // 简单干扰
            for(let i=0; i<5; i++){
                ctx.strokeStyle = `rgba(0,0,0,${Math.random()})`;
                ctx.beginPath();
                ctx.moveTo(Math.random()*120, Math.random()*50);
                ctx.lineTo(Math.random()*120, Math.random()*50);
                ctx.stroke();
            }
        }
        drawCaptcha();

        document.getElementById('submit-btn').onclick = () => {
            if(captchaInput.value === currentCode) alert("验证通过！");
            else addLog("系统提示: 验证码校验失败", "");
        };
    </script>
    </body>
    </html>
    """
    return html_content


if __name__ == "__main__":
    import uvicorn

    # 启动 8080 端口
    uvicorn.run(app, host="0.0.0.0", port=8080)
