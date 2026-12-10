#requires -Version 7.0

if ($PSVersionTable.PSEdition -ne 'Core') {
    Write-Error '请使用 PowerShell Core 7 运行 ./build_device_manager.ps1'
    exit 1
}

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

uv sync
. .\.venv\Scripts\Activate.ps1
pyinstaller `
    --name scope-device-manager `
    --windowed `
    --onefile `
    --icon img/logo.ico `
    --add-data=js/DeviceDataDecode.json:js `
    --add-data=js/DeviceDataEncode.json:js `
    main_device_manager.py
