import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ensureViewer } from "./viewerBootstrap";
import { consoleSecret, withConsoleSecret } from "./consoleSecret";

// P126: served by the local console, the viewer is chosen before the app (and
// relayEnv's VIEWER_ID) loads; served by a relay, identity is build-time.
const viaConsole = import.meta.env.VITE_EMPORIA_MODE === "console";
// The console's page secret leaves the address bar before the router reads the hash.
if (viaConsole) consoleSecret();

(viaConsole
  ? ensureViewer(() => fetch("/agents", withConsoleSecret({ credentials: "same-origin" }))
      .then((r) => r.json()).then((d) => d.agents as string[]))
  : Promise.resolve()
).then(async () => {
  const { default: Root } = await import("./Root.tsx");
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <Root />
    </StrictMode>
  );
});
