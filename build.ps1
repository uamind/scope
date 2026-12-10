#requires -Version 7.0

if ($PSVersionTable.PSEdition -ne 'Core') {
    Write-Error '请使用 PowerShell Core 7 运行 ./build.ps1'
    exit 1
}

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

uv sync
. .\.venv\Scripts\Activate.ps1
pyinstaller `
    --name scope `
    --console `
    --onefile `
    --collect-all chardet `
    --collect-submodules nodriver.core `
    --collect-submodules nodriver.cdp `
    --hidden-import="0deeb2fec52624e647be__mypyc" `
    --hidden-import="libs.browser_driver.nodriver_backend" `
    --hidden-import="libs.browser_driver.playwright_backend" `
    --icon img/logo.ico `
    --add-data=ui:ui `
    --add-data=ui_web:ui_web `
    --add-data=img:img `
    --add-data=js/DeviceDataEncode.json:js `
    --add-data=libs/browser_provision/browsers.lock.json:libs/browser_provision `
    mainbo.py
