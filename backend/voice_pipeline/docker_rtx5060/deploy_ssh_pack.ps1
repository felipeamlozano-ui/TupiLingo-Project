<#
.SYNOPSIS
    Packages and deploys the TupiLingo Voice Data Plane & 5-Gate Bunker to Node 2 (RTX 5060)
    over Tailscale SSH, then opens the loopback port-forward tunnel (127.0.0.1:8000).
#>
[CmdletBinding()]
param(
    [string]$RemoteUser = "Felipe",
    [string]$RemoteHost = "100.79.69.39",
    [string]$RemoteDir = "~/tupilingo_voice_bunker",
    [int]$LocalPort = 8000,
    [int]$RemotePort = 8000,
    [switch]$OpenTunnelOnly,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VoicePipelineRoot = Split-Path -Parent $ScriptDir
$TargetSsh = "${RemoteUser}@${RemoteHost}"

$TunnelArgs = @(
    "-N",
    "-L", "${LocalPort}:127.0.0.1:${RemotePort}",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
    "-o", "ExitOnForwardFailure=yes",
    $TargetSsh
)

if (-not $OpenTunnelOnly) {
    $StagingArchive = Join-Path $env:TEMP "tupilingo_voice_pipeline_rtx5060.tar.gz"
    Write-Host "[1/3] Packing voice_pipeline from $VoicePipelineRoot -> $StagingArchive"
    if (-not $DryRun) {
        tar -czf $StagingArchive `
            --exclude=".rtx_ram_cache" `
            --exclude="output_shards" `
            --exclude="__pycache__" `
            --exclude="*.pyc" `
            --exclude="voice_checkpoint.db*" `
            -C $VoicePipelineRoot .
    }

    Write-Host "[2/3] Transferring & building RTX 5060 container on $TargetSsh ($RemoteDir)"
    $RemoteBuildCmd = "mkdir -p $RemoteDir && tar -xzf ~/tupilingo_voice_pipeline_rtx5060.tar.gz -C $RemoteDir && cd $RemoteDir/docker_rtx5060 && docker compose -f docker-compose.rtx5060.yml up -d --build"
    if ($DryRun) {
        Write-Host "[DRY-RUN] scp $StagingArchive ${TargetSsh}:~/tupilingo_voice_pipeline_rtx5060.tar.gz"
        Write-Host "[DRY-RUN] ssh $TargetSsh `"$RemoteBuildCmd`""
    }
    else {
        scp $StagingArchive "${TargetSsh}:~/tupilingo_voice_pipeline_rtx5060.tar.gz"
        ssh $TargetSsh $RemoteBuildCmd
        Remove-Item -Path $StagingArchive -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "[3/3] Opening Tailscale SSH loopback tunnel 127.0.0.1:${LocalPort} -> ${TargetSsh}:127.0.0.1:${RemotePort}"
if ($DryRun) {
    Write-Host "[DRY-RUN] ssh $($TunnelArgs -join ' ')"
}
else {
    & ssh @TunnelArgs
}
