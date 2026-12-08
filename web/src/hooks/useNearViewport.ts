import { useEffect, useRef, useState } from "react";

/**
 * Returns [ref, visible] where `visible` latches to true once the element
 * comes within `rootMargin` of the viewport.
 */
export function useNearViewport<T extends HTMLElement = HTMLElement>(
  rootMargin = "350px",
): [React.RefObject<T | null>, boolean] {
  const ref = useRef<T | null>(null);
  const [visible, setVisible] = useState(
    () => typeof IntersectionObserver === "undefined",
  );

  useEffect(() => {
    if (visible) return;
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [visible, rootMargin]);

  return [ref, visible];
}
