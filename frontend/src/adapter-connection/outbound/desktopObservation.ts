import { captureRealtimeDesktopScreenshot } from "./desktopCapture.js";

export async function captureObservationFrame(): Promise<
  { ok: true; data: string; mime_type: "image/jpeg" } | { ok: false; error: string }
> {
  const image = await captureRealtimeDesktopScreenshot("observation");
  if (!image) return { ok: false, error: "desktop_capture_unavailable" };
  const omittedImagePrefix = "[image omitted]";
  const data = image.data.startsWith(omittedImagePrefix)
    ? image.data.slice(omittedImagePrefix.length)
    : image.data;
  if (!data || data.length > 1_000_000) {
    return { ok: false, error: "desktop_capture_too_large" };
  }
  return { ok: true, data, mime_type: "image/jpeg" };
}
