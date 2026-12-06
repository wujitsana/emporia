export function LiveMark({ live }: { live?: boolean }) {
  if (!live) return null;
  return <span className="e-live-mark">live</span>;
}
