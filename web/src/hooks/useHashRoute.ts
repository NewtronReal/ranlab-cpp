// The smallest router that works: the URL hash. "#/labs/x" → ["labs", "x"].
// No server configuration needed (the server only ever serves index.html).
import { useEffect, useState } from "react";

function parse(hash: string): string[] {
  return hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
}

export function useHashRoute(): string[] {
  const [route, setRoute] = useState(() => parse(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}
