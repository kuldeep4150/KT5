/* The KT5 logo on a white plate, so it reads the same on the light and dark looks. */
import { LOGO_SRC } from "../lib/logoData";

export default function Logo({ height = 36, className = "" }: { height?: number; className?: string }) {
  return (
    <span className={`inline-flex shrink-0 items-center rounded-xl bg-white px-2.5 shadow-md ring-1 ring-black/10 ${className}`}
      style={{ height: height + 12 }}>
      <img src={LOGO_SRC} alt="KT5 - Manage, Serve, Grow" style={{ height }} className="w-auto select-none" draggable={false} />
    </span>
  );
}
