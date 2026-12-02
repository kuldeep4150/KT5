import { useEffect, useState } from "react";

const QUERY = "(max-width: 767px)"; // the same break as Tailwind's md: wider screens keep the desktop layout

/** True on a phone-sized screen; follows rotation and window resizing. */
export function useIsMobile(): boolean {
  const [mobile, setMobile] = useState(() => typeof window !== "undefined" && window.matchMedia(QUERY).matches);
  useEffect(() => {
    const query = window.matchMedia(QUERY);
    const change = () => setMobile(query.matches);
    query.addEventListener("change", change);
    change();
    return () => query.removeEventListener("change", change);
  }, []);
  return mobile;
}
