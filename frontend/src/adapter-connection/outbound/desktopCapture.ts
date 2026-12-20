import { desktopHostPort } from "../../desktop-bridge/desktopHostPort.js";

export interface DesktopCaptureImagePayload {
  data: Uint8Array;
  mime_type: "image/jpeg";
  source: "screen";
  captured_at: string;
}

let pendingCapture: Promise<DesktopCaptureImagePayload | null> | null = null;
let captureSequence = 0;
let captureNeedsRecovery = false;
let displayStream: MediaStream | null = null;
let displayVideo: HTMLVideoElement | null = null;
let displayCanvas: OffscreenCanvas | null = null;

async function ensureDisplayStream(): Promise<MediaStream | null> {
  if (displayStream?.active && displayVideo) return displayStream;
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getDisplayMedia) return null;

  const stream = await navigator.mediaDevices.getDisplayMedia({
    video: { displaySurface: "monitor" },
    audio: false,
  });
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.srcObject = stream;
  await video.play();
  if (video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
    await new Promise<void>((resolve) => {
      video.addEventListener("loadeddata", () => resolve(), { once: true });
    });
  }

  displayStream = stream;
  displayVideo = video;
  console.info(
    `[DesktopCapture] display stream ready width=${video.videoWidth} height=${video.videoHeight}`,
  );
  stream.getVideoTracks()[0]?.addEventListener("ended", () => {
    if (displayStream === stream) {
      displayStream = null;
      displayVideo = null;
      displayCanvas = null;
    }
  }, { once: true });
  return stream;
}

async function captureFromDisplayStream(): Promise<DesktopCaptureImagePayload | null> {
  const stream = await ensureDisplayStream();
  const video = displayVideo;
  const canvas = displayCanvas;
  if (!stream || !video || !stream.active) return null;

  const width = video.videoWidth;
  const height = video.videoHeight;
  if (width <= 0 || height <= 0) return null;
  if (!displayCanvas || displayCanvas.width !== width || displayCanvas.height !== height) {
    displayCanvas = new OffscreenCanvas(width, height);
  }
  const context = displayCanvas.getContext("2d", { alpha: false });
  if (!context) return null;
  context.drawImage(video, 0, 0, width, height);
  const blob = await displayCanvas.convertToBlob({ type: "image/jpeg", quality: 0.62 });
  return {
    data: new Uint8Array(await blob.arrayBuffer()),
    mime_type: "image/jpeg",
    source: "screen",
    captured_at: new Date().toISOString(),
  };
}

export async function captureRealtimeDesktopScreenshot(
  purpose: "foreground" | "observation" = "foreground",
): Promise<DesktopCaptureImagePayload | null> {
  const capture = desktopHostPort.getApi()?.captureDesktopScreenshot;
  if (!capture) {
    console.warn("[DesktopCapture] Desktop capture bridge is unavailable");
    return null;
  }
  // Automatic sampling must not accumulate native requests after a hang.
  // A user-triggered screenshot can still make a fresh recovery attempt.
  if (purpose === "observation" && captureNeedsRecovery) return null;
  if (pendingCapture === null) {
    // Share the bounded operation, not the native IPC promise: a timed-out
    // capture must release the slot so foreground screenshots can recover.
    const operation = (async (): Promise<DesktopCaptureImagePayload | null> => {
      const sequence = ++captureSequence;
      const captureStartedAt = performance.now();
      let timeout: ReturnType<typeof setTimeout> | undefined;
      try {
        const displayMediaAvailable = typeof navigator !== "undefined"
          && Boolean(navigator.mediaDevices?.getDisplayMedia);
        const native = displayMediaAvailable
          ? captureFromDisplayStream().catch((error: unknown) => {
            console.warn("[DesktopCapture] Display stream capture failed.", error);
            return null;
          })
          : capture(purpose);
        void native.then(() => {
          // Late completion permits a new capture; never reuse its old image.
          if (sequence === captureSequence) captureNeedsRecovery = false;
        }, () => undefined);
        const result = await Promise.race([
          native,
          new Promise<never>((_resolve, reject) => {
            timeout = setTimeout(() => {
              captureNeedsRecovery = true;
              reject(new Error("desktop_capture_timeout"));
            }, 10_000);
          }),
        ]);
        if (purpose === "observation") {
          console.info(
            `[DesktopCapture] purpose=observation result=${result ? "ok" : "empty"} `
            + `captureRoundTripMs=${(performance.now() - captureStartedAt).toFixed(1)} `
            + `payloadBytes=${result?.data.byteLength ?? 0}`,
          );
        }
        if (!result) console.warn("[DesktopCapture] Desktop capture returned no image");
        return result ?? null;
      } catch (error) {
        console.warn("[DesktopCapture] Failed to capture realtime desktop screenshot", error);
        return null;
      } finally {
        clearTimeout(timeout);
      }
    })();
    pendingCapture = operation;
    void operation.finally(() => {
      // A late native response cannot replace a newer operation's result.
      if (pendingCapture === operation) pendingCapture = null;
    });
  }
  return pendingCapture;
}
