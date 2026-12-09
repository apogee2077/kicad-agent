# 批量跑 eval/tasks.json 里的设计任务，逐个记录通过/失败与运行目录。
#
# 用法（在 kicad-agent 目录或任意位置执行）：
#   pwsh -File eval\run_tasks.ps1                     # 跑全部任务（真实模型）
#   pwsh -File eval\run_tasks.ps1 -Tasks T01,T09      # 只跑指定任务
#   pwsh -File eval\run_tasks.ps1 -WithRevise         # 每个任务跑完再跑一次追问修正
#   pwsh -File eval\run_tasks.ps1 -DryRun             # 只打印将执行的命令，不调模型
#
# 产物：out/batch/<时间戳>/<任务编号>.log、summary.csv、summary.md
# 退出码：全部通过为 0，有失败为 1。

param(
    [string[]]$Tasks = @(),
    [ValidateSet('openai', 'auto', 'fixture')][string]$Provider = 'openai',
    [switch]$NoErc,
    [switch]$WithRevise,
    [switch]$DryRun,
    [string]$OutDir = ''
)

$ErrorActionPreference = 'Stop'
# 兼容 -Tasks T01,T09 这种用逗号写在一个参数里的形式
$Tasks = @($Tasks | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$evalDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $evalDir
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "找不到虚拟环境: $py（先在项目根目录 python -m venv .venv 并安装依赖）" }

$all = Get-Content (Join-Path $evalDir 'tasks.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$selected = if ($Tasks.Count -gt 0) {
    $unknown = $Tasks | Where-Object { $_ -notin $all.id }
    if ($unknown) { throw "未知任务编号: $($unknown -join ', ')" }
    $all | Where-Object { $Tasks -contains $_.id }
} else { $all }

if (-not $OutDir) { $OutDir = Join-Path $root ('out\batch\' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$env:PYTHONIOENCODING = 'utf-8'
$env:NO_COLOR = '1'

function Get-RunInfo([string]$text) {
    $status = 'unknown'
    $dir = ''
    $m = [regex]::Match($text, '本次运行:\s*(\w+)')
    if ($m.Success) { $status = $m.Groups[1].Value }
    $m = [regex]::Match($text, '实验记录:\s*(\S+)')
    if ($m.Success) { $dir = $m.Groups[1].Value }
    return [pscustomobject]@{ status = $status; dir = $dir }
}

function Invoke-Agent([string[]]$argv, [string]$logPath) {
    $start = Get-Date
    & $py @argv 2>&1 | Tee-Object -FilePath $logPath
    $rc = $LASTEXITCODE
    $secs = [int]((Get-Date) - $start).TotalSeconds
    $info = Get-RunInfo (Get-Content $logPath -Raw -Encoding UTF8)
    return [pscustomobject]@{ rc = $rc; seconds = $secs; status = $info.status; run_dir = $info.dir }
}

Write-Host ''
Write-Host ('=' * 72)
Write-Host ("任务集: {0} 个 | provider: {1} | 输出: {2}" -f $selected.Count, $Provider, $OutDir)
Write-Host ('=' * 72)

Push-Location $root
try {
    $rows = @()
    foreach ($t in $selected) {
        Write-Host ''
        Write-Host ('-' * 72)
        Write-Host ("[{0}] {1}（{2}）" -f $t.id, $t.title, $t.tier)
        Write-Host ('-' * 72)

        $argv = @('-X', 'utf8', 'agent.py', 'design', $t.requirement, '--provider', $Provider)
        if ($t.profile) { $argv += @('--profile', $t.profile) }
        if ($NoErc) { $argv += '--no-erc' }

        if ($DryRun) {
            Write-Host ("将执行: python {0}" -f ($argv -join ' '))
            continue
        }

        $designLog = Join-Path $OutDir ($t.id + '.log')
        $r = Invoke-Agent $argv $designLog

        $reviseStatus = ''
        if ($WithRevise -and $r.status -eq 'passed' -and $r.run_dir) {
            $designJson = Join-Path (Join-Path $root $r.run_dir) 'design.json'
            if (Test-Path $designJson) {
                Write-Host ''
                Write-Host ("[{0}] 追问修正: {1}" -f $t.id, $t.revise)
                $reviseLog = Join-Path $OutDir ($t.id + '-revise.log')
                $rv = Invoke-Agent @('-X', 'utf8', 'agent.py', 'revise', $designJson, $t.revise,
                                     '--provider', $Provider) $reviseLog
                $reviseStatus = $rv.status
                if ($rv.status -ne 'passed') {
                    Write-Host ("  修正未通过: rc={0}, 记录 {1}" -f $rv.rc, $rv.run_dir) -ForegroundColor Yellow
                }
            }
            else {
                $reviseStatus = 'no-design'
            }
        }

        $rows += [pscustomobject]@{
            id           = $t.id
            tier         = $t.tier
            title        = $t.title
            profile      = $t.profile
            design       = $r.status
            revise       = $reviseStatus
            rc           = $r.rc
            seconds      = $r.seconds
            run_dir      = $r.run_dir
        }
        Write-Host ("结果: {0}  耗时 {1}s  记录 {2}" -f $r.status, $r.seconds, $r.run_dir)
    }

    if ($DryRun) { Write-Host ''; Write-Host 'DryRun 完成，未调用模型。'; return }

    # ---- 汇总 ----
    $csv = Join-Path $OutDir 'summary.csv'
    $rows | Export-Csv -Path $csv -Encoding UTF8

    $md = @('# 批量测试结果', '', ("- 时间：{0}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')),
             ("- provider：{0}" -f $Provider),
             ("- ERC：{0}" -f $(if ($NoErc) { '显式跳过' } else { '默认开启' })),
             ("- 带追问修正：{0}" -f $(if ($WithRevise) { '是' } else { '否' })), '',
             '| 任务 | 档位 | 设计 | 修正 | 耗时(s) | 实验记录 |',
             '| --- | --- | --- | --- | --- | --- |')
    foreach ($r in $rows) {
        $md += ("| {0} {1} | {2} | {3} | {4} | {5} | {6} |" -f $r.id, $r.title, $r.tier, $r.design,
                $(if ($r.revise) { $r.revise } else { '-' }), $r.seconds, $r.run_dir)
    }
    $md | Set-Content -Path (Join-Path $OutDir 'summary.md') -Encoding UTF8

    Write-Host ''
    Write-Host ('=' * 72)
    $rows | Format-Table id, tier, design, revise, seconds, run_dir -AutoSize
    $failed = @($rows | Where-Object { $_.design -ne 'passed' }).Count
    Write-Host ("通过 {0}/{1}；汇总: {2}" -f ($rows.Count - $failed), $rows.Count, $csv)
    if ($failed -gt 0) { exit 1 }
}
finally {
    Pop-Location
}