import { useEffect, useState } from "react";
import App from "./App";
import { onRouteChange, watchFromHash } from "./dashboardRoute";
import { MODE } from "./transport";
import { WatchRoute } from "./watch/WatchRoute";

/**
 * What the page shows: the app, or, in the local console only, a watch card (`#/watch/...`), which has no app around
 * it. Leaving a card (Esc, a link) goes back to the app.
 */
export default function Root() {
  const [route, setRoute] = useState(() => (MODE === "console" ? watchFromHash() : null));
  useEffect(() => (MODE === "console" ? onRouteChange(() => setRoute(watchFromHash())) : undefined), []);
  return route ? <WatchRoute route={route} /> : <App />;
}
