/* Small line icons, drawn here so nothing is loaded from elsewhere. */
const PATHS = {
  grid: "M2 2h5v7H2zM9 2h5v4H9zM9 8h5v6H9zM2 11h5v3H2z",
  chart: "M2 13h12M3 10l3-4 3 2 4-5",
  list: "M3 2h10v12H3zM5.5 5.5h5M5.5 8h5M5.5 10.5h3",
  wallet: "M2 4h12v9H2zM2 6.5h12M10.5 9.5h1.5",
  card: "M1.5 4h13v8h-13zM8 6a2 2 0 1 0 0 4 2 2 0 0 0 0-4M3.5 6.5v3M12.5 6.5v3",
  user: "M8 2.5a3 3 0 1 0 0 6 3 3 0 0 0 0-6M2.5 14c.5-3 2.8-4 5.5-4s5 1 5.5 4",
  star: "M8 1.8l1.9 3.9 4.3.6-3.1 3 .7 4.3L8 11.6l-3.8 2 .7-4.3-3.1-3 4.3-.6z",
  bell: "M4 11V7a4 4 0 0 1 8 0v4l1 1.500H3zM6.500 14h3",
  bars: "M2.500 2.500h11v11h-11zM5.500 11V8M8 11V5M10.500 11V7",
  help: "M3 9V7.500a5 5 0 0 1 10 0V9M2.500 8.500h2v3h-2zM11.500 8.500h2v3h-2zM12.500 11.500c0 1.700-1.800 2.500-4 2.500",
  logout: "M6.500 2.500h-4v11h4M7 8h7M11 5l3 3-3 3",
  menu: "M3 4.500h10M3 8h10M3 11.500h10",
  moon: "M12.500 10.500A5.500 5.500 0 0 1 5.500 3.500a5.500 5.500 0 1 0 7 7",
  sun: "M8 5a3 3 0 1 0 0 6 3 3 0 0 0 0-6M8 1v1.500M8 13.500V15M1 8h1.500M13.500 8H15M3 3l1 1M12 12l1 1M13 3l-1 1M4 12l-1 1",
  down: "M4 6l4 4 4-4",
  mail: "M2 3.5h12v9H2zM2.5 4l5.5 4.5L13.5 4",
  lock: "M3.5 7.5h9v6h-9zM5.5 7.5V5a2.5 2.5 0 0 1 5 0v2.5",
  eye: "M1.5 8s2.4-4 6.5-4 6.5 4 6.5 4-2.4 4-6.5 4-6.5-4-6.5-4M8 6.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3",
  bolt: "M9 1.5L3.5 9H8l-1 5.5L12.5 7H8z",
  phone: "M4.5 1.5h7v13h-7zM7 12.5h2",
  chat: "M2 2.5h12v8.500H7l-3.500 3v-3H2zM5 5.500h6M5 8h4",
  trend: "M1.5 11.5L5.5 7l3 2.5 6-6M11 3.5h3.5V7", // a rising price line: "open the chart"
  // a solid bin: lid, handle and body (drawn filled)
  trash: "M6 1.5h4l.8 1.1H14v1.9H2V2.6h3.2zM3 5.6h10l-.6 8.2c0 .6-.5 1-1.1 1H4.7c-.6 0-1.1-.4-1.1-1z",
} as const;
export type IconName = keyof typeof PATHS;

const SOLID: IconName[] = ["trash"];

export function Icon({ name, size = 15 }: { name: IconName; size?: number }) {
  const solid = SOLID.includes(name);
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill={solid ? "currentColor" : "none"} stroke={solid ? "none" : "currentColor"}
      strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="shrink-0">
      <path d={PATHS[name]} />
    </svg>
  );
}
