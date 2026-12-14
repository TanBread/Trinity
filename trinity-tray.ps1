# trinity-tray.ps1 - Trinity background supervisor (the "Hex model").
#
# The tray is the visible handle to an invisible service:
#   - starts the proxy on launch (and respawns it within 60s if it dies)
#   - "Open dashboard" attaches the GUI to whatever is already running
#   - closing the dashboard changes NOTHING - the work is all background
#   - "Close tray" leaves Trinity running; "Stop Trinity" ends it
#
# Autostart: a shortcut in shell:startup runs this hidden at logon.
# Zero dependencies - PowerShell + WinForms only.

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Python = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$Repo   = "C:\Users\green\Documents\Default Project\Trinity"
$Proxy  = Join-Path $Repo "proxy.py"
$Log    = Join-Path $Repo "trinity-proxy.log"
$Port   = 11435

function Test-Trinity {
    try {
        return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    } catch { return $false }
}

function Start-Trinity {
    if (Test-Trinity) { return }
    try {
        $env:TRINITY_DASHBOARD_OPEN = "0"   # silent mode: never pop a browser
        Start-Process -FilePath $Python `
            -ArgumentList @("-u", "`"$Proxy`"") `
            -WorkingDirectory $Repo `
            -WindowStyle Hidden `
            -RedirectStandardOutput $Log `
            -RedirectStandardError "$Log.err"
    } catch { }
}

function Stop-Trinity {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*proxy.py*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

# --- bring the service up (or attach if it is already running) ---
Start-Trinity

# --- tray icon ---
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Icon = [System.Drawing.SystemIcons]::Application
$notify.Text = "Trinity - starting..."
$notify.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$itemDash = $menu.Items.Add("Open Trinity GUI")
$itemDash.Add_Click({ Start-Process -FilePath ($Python -replace "python\.exe$", "pythonw.exe") -ArgumentList "`"$Repo\gui.py`"" })
$itemLog = $menu.Items.Add("Open log")
$itemLog.Add_Click({ Start-Process notepad.exe -ArgumentList "`"$Log`"" })
$menu.Items.Add("-") | Out-Null
$itemStop = $menu.Items.Add("Stop Trinity")
$itemStop.Add_Click({
    Stop-Trinity
    $notify.Visible = $false
    [System.Windows.Forms.Application]::Exit()
})
$itemExit = $menu.Items.Add("Close tray (keep Trinity running)")
$itemExit.Add_Click({
    $notify.Visible = $false
    [System.Windows.Forms.Application]::Exit()
})
$notify.ContextMenuStrip = $menu

# --- watchdog: dead proxy gets replaced within 60s; tooltip = live status ---
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 60000
$timer.Add_Tick({
    if (-not (Test-Trinity)) { Start-Trinity }
    $notify.Text = if (Test-Trinity) { "Trinity - running" } else { "Trinity - starting..." }
})
$timer.Start()

[void][System.Windows.Forms.Application]::Run()
