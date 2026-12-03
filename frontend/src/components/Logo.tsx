/* The KT5 logo with no box behind it. On dark surfaces (the navy bars, the sign-in page) the navy letters
 * are shown in a pale blue so they stay readable; elsewhere it follows the light or dark look. */
import { LOGO_PALE_SRC, LOGO_SRC } from "../lib/logoData";
import { useTheme } from "../store/theme";

export default function Logo({ height = 36, className = "", surface = "auto" }:
  { height?: number; className?: string; surface?: "auto" | "dark" }) {
  const mode = useTheme((s) => s.mode);
  const pale = surface === "dark" || mode === "dark";
  return (
    <img src={pale ? LOGO_PALE_SRC : LOGO_SRC} alt="KT5 - Manage, Serve, Grow" style={{ height }}
      className={`w-auto shrink-0 select-none ${className}`} draggable={false} />
  );
}
