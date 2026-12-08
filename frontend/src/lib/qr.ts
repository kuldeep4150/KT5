/* The wallet's QR picture: shrink the upload, and read it back where the browser can. */

/** The server accepts requests up to 64 KB, so the picture (as a data URL) must stay below this. */
export const QR_LIMIT = 56_000;

/** Try ever smaller versions until one fits; a QR code stays readable well below 300 pixels. */
export const ATTEMPTS: [number, "image/png" | "image/jpeg"][] = [
  [480, "image/png"], [400, "image/png"], [480, "image/jpeg"], [320, "image/png"], [320, "image/jpeg"], [256, "image/jpeg"],
];

/** Round every colour to a few steps: a QR code loses nothing, and the picture compresses far
 *  better, so it can stay large and sharp. Changes `pixels` (RGBA) in place. */
export function posterize(pixels: Uint8ClampedArray): void {
  for (let i = 0; i < pixels.length; i += 4) {
    for (let c = 0; c < 3; c++) pixels[i + c] = Math.round(pixels[i + c] / 85) * 85;
  }
}

export async function shrink(file: File): Promise<string> {
  if (!/^image\/(png|jpeg)$/.test(file.type)) throw new Error("Choose a PNG or JPG picture of the QR code.");
  // createImageBitmap reads the file directly: the page's content policy allows no temporary image links
  const bitmap = await createImageBitmap(file);
  for (const [size, type] of ATTEMPTS) {
    const scale = Math.min(1, size / Math.max(bitmap.width, bitmap.height));
    const w = Math.round(bitmap.width * scale);
    const h = Math.round(bitmap.height * scale);
    const margin = Math.round(Math.max(w, h) * 0.06); // scanners need a white border
    const canvas = document.createElement("canvas");
    canvas.width = w + 2 * margin;
    canvas.height = h + 2 * margin;
    const g = canvas.getContext("2d");
    if (!g) break;
    g.fillStyle = "#ffffff";
    g.fillRect(0, 0, canvas.width, canvas.height);
    g.drawImage(bitmap, margin, margin, w, h);
    if (type === "image/png") {
      const image = g.getImageData(0, 0, canvas.width, canvas.height);
      posterize(image.data);
      g.putImageData(image, 0, 0);
    }
    const url = canvas.toDataURL(type, 0.9);
    if (url.length <= QR_LIMIT) return url;
  }
  throw new Error("That picture is too detailed. Use a plain screenshot of the QR code.");
}

type Detector = { detect(source: ImageBitmapSource): Promise<{ rawValue: string }[]> };

/** What the QR code says, or null when this browser can't read QR codes (or finds none). */
export async function readQr(file: File): Promise<string | null> {
  const Reader = (globalThis as { BarcodeDetector?: new (o: { formats: string[] }) => Detector }).BarcodeDetector;
  if (!Reader) return null;
  try {
    const found = await new Reader({ formats: ["qr_code"] }).detect(await createImageBitmap(file));
    return found[0]?.rawValue ?? null;
  } catch {
    return null;
  }
}

/** Wallet apps may write "tron:ADDRESS" or "ethereum:ADDRESS@56?...": compare only the address. */
export function addressInQr(text: string): string {
  return text.trim().replace(/^[a-z]+:/i, "").split(/[@?/]/)[0];
}

export const sameAddress = (network: string, a: string, b: string) =>
  network === "BEP20" ? a.toLowerCase() === b.toLowerCase() : a === b;
