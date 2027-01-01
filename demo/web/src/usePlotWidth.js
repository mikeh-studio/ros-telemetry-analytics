import { useEffect, useRef, useState } from "react";

// Keep SVG axes and pointer coordinates in CSS pixels at every panel width.
export default function usePlotWidth() {
  const plot = useRef(null);
  const [width, setWidth] = useState(700);
  useEffect(() => {
    if (!plot.current || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width > 0) setWidth(entry.contentRect.width);
    });
    observer.observe(plot.current);
    return () => observer.disconnect();
  }, []);
  return [plot, width];
}
