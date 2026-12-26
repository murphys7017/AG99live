import { spawn, type ChildProcess } from "node:child_process";
import type { DesktopMediaState } from "../../src/types/desktopMedia";
import { DESKTOP_MEDIA_SCHEMA } from "../../src/types/desktopMedia";

const POLL_SECONDS = 3;
const RESTART_DELAY_MS = 5000;
const MAX_LINE_LENGTH = 16 * 1024;

const MEDIA_MONITOR_SCRIPT = String.raw`
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$propertiesType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 } | Select-Object -First 1
if ($null -eq $asTask) { throw 'windows_runtime_as_task_unavailable' }
$managerTask = $asTask.MakeGenericMethod($managerType).Invoke($null, @($managerType::RequestAsync()))
$managerTask.Wait()
$manager = $managerTask.Result
while ($true) {
  $snapshot = @{
    schema_version = 'ag99live.desktop_media.v1'
    available = $false
    unavailable_reason = 'no_active_session'
    state = 'unknown'
    session_id = $null
    track = $null
    position_ms = $null
    duration_ms = $null
    observed_at_epoch_ms = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
  }
  $session = $manager.GetCurrentSession()
  if ($null -ne $session) {
    $info = $session.GetPlaybackInfo()
    $status = if ($null -eq $info) { 'unknown' } else { $info.PlaybackStatus.ToString() }
    $playbackState = switch ($status) {
      'Playing' { 'playing'; break }
      'Paused' { 'paused'; break }
      'Stopped' { 'stopped'; break }
      default { 'unknown' }
    }
    $mediaTask = $asTask.MakeGenericMethod($propertiesType).Invoke($null, @($session.TryGetMediaPropertiesAsync()))
    $mediaTask.Wait()
    $properties = $mediaTask.Result
    $timeline = $session.GetTimelineProperties()
    $track = @{
      title = [string]$properties.Title
      artist = [string]$properties.Artist
      album = [string]$properties.AlbumTitle
    }
    $snapshot.available = $true
    $snapshot.unavailable_reason = $null
    $snapshot.state = $playbackState
    $snapshot.session_id = [string]$session.SourceAppUserModelId
    $snapshot.track = $track
    if ($timeline.Position.TotalMilliseconds -ge 0) {
      $snapshot.position_ms = [int64]$timeline.Position.TotalMilliseconds
    }
    if ($timeline.EndTime.TotalMilliseconds -gt 0) {
      $snapshot.duration_ms = [int64]$timeline.EndTime.TotalMilliseconds
    }
  }
  [Console]::Out.WriteLine((ConvertTo-Json -InputObject $snapshot -Compress -Depth 4))
  Start-Sleep -Seconds ${POLL_SECONDS}
}
`;

export interface DesktopMediaMonitor {
  stop: () => void;
}

export function startDesktopMediaMonitor(
  onState: (state: DesktopMediaState) => void,
): DesktopMediaMonitor {
  let child: ChildProcess | null = null;
  let restartTimer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  let outputBuffer = "";

  function publishUnavailable(): void {
    onState({
      schema_version: DESKTOP_MEDIA_SCHEMA,
      available: false,
      unavailable_reason: "source_unavailable",
      state: "unknown",
      session_id: null,
      track: null,
      position_ms: null,
      duration_ms: null,
      observed_at_epoch_ms: Date.now(),
    });
  }

  function scheduleRestart(): void {
    if (stopped || restartTimer !== undefined) return;
    restartTimer = setTimeout(() => {
      restartTimer = undefined;
      start();
    }, RESTART_DELAY_MS);
  }

  function start(): void {
    if (stopped || process.platform !== "win32") return;
    outputBuffer = "";
    const encodedCommand = Buffer.from(MEDIA_MONITOR_SCRIPT, "utf16le").toString("base64");
    const current = spawn(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encodedCommand],
      { windowsHide: true, stdio: ["ignore", "pipe", "ignore"] },
    );
    child = current;
    current.stdout?.setEncoding("utf8");
    current.stdout?.on("data", (chunk: string) => {
      outputBuffer += chunk;
      if (outputBuffer.length > MAX_LINE_LENGTH && !outputBuffer.includes("\n")) {
        outputBuffer = "";
        return;
      }
      let lineEnd = outputBuffer.indexOf("\n");
      while (lineEnd >= 0) {
        const line = outputBuffer.slice(0, lineEnd).trim();
        outputBuffer = outputBuffer.slice(lineEnd + 1);
        if (line.length > MAX_LINE_LENGTH) {
          console.warn("[DesktopMedia] ignored oversized system media snapshot.");
        } else if (line) {
          acceptSnapshot(line);
        }
        lineEnd = outputBuffer.indexOf("\n");
      }
    });
    current.once("error", (error) => {
      console.warn("[DesktopMedia] system media monitor failed to start.", error);
      if (child !== current) return;
      child = null;
      if (!stopped) {
        publishUnavailable();
        scheduleRestart();
      }
    });
    current.once("close", (code) => {
      if (child !== current) return;
      child = null;
      if (!stopped) {
        if (code !== 0) console.warn("[DesktopMedia] system media monitor exited.", { code });
        publishUnavailable();
        scheduleRestart();
      }
    });
  }

  function acceptSnapshot(line: string): void {
    try {
      const parsed = JSON.parse(line) as Partial<DesktopMediaState>;
      const unavailableReason = parsed.unavailable_reason;
      if (
        parsed.schema_version !== DESKTOP_MEDIA_SCHEMA
        || typeof parsed.available !== "boolean"
        || (parsed.available
          ? unavailableReason !== null
          : unavailableReason !== "no_active_session"
            && unavailableReason !== "source_unavailable")
        || !["playing", "paused", "stopped", "unknown"].includes(String(parsed.state))
        || !Number.isSafeInteger(parsed.observed_at_epoch_ms)
      ) {
        return;
      }
      onState(parsed as DesktopMediaState);
    } catch {
      console.warn("[DesktopMedia] ignored malformed system media snapshot.");
    }
  }

  start();
  return {
    stop: () => {
      stopped = true;
      if (restartTimer !== undefined) clearTimeout(restartTimer);
      restartTimer = undefined;
      child?.kill();
      child = null;
    },
  };
}
