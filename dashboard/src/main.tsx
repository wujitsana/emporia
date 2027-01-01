import "./ui/kit/global.css";
import "./dashboard.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ensureViewer } from "./viewerBootstrap";
import { adoptConsoleSecret, withConsoleSecret } from "./consoleSecret";
import { CAPTURE } from "./capture";
import { applyTheme } from "./themeConfig";
import { FramedScreen } from "./ui/screens";
import { FINDING, NO_ANSWER, OPENING, SLOW, storedTheme, TRY_AGAIN } from "./ui/screenWords";

// P126: served by the local console, the viewer is chosen before the app (and
// relayEnv's VIEWER_ID) loads; served by a relay, identity is build-time.
const viaConsole = import.meta.env.VITE_EMPORIA_MODE === "console";

const root = createRoot(document.getElementById("root")!);
// The app puts the same look on the body when it draws.
applyTheme(...storedTheme(), { fade: false, capture: CAPTURE });

async function start(): Promise<void> {
  const since = performance.now();
  const say = (line: string) => root.render(<FramedScreen key={since} busy line={line} slow={SLOW} since={since} />);
  const stop = (retry: () => void) => root.render(
    <FramedScreen
      key="failed"
      line={NO_ANSWER}
      detail={"The local console did not answer. If it has stopped, start it again and open the link it prints:\n"
        + "python -m emporia.console"}
      action={{ name: "retry", label: TRY_AGAIN, onPress: retry }}
    />,
  );
  let silent = false;
  if (viaConsole) {
    say(FINDING);
    // The console's page secret leaves the address bar (synchronously, before the router reads the hash) and is kept
    // only if the console accepts it.
    await adoptConsoleSecret();
    await ensureViewer(() => fetch("/agents", withConsoleSecret({ credentials: "same-origin" }))
        .catch((e: unknown) => { silent = true; throw e; })
        .then((r) => r.json()).then((d) => d.agents as string[]),
      undefined, new URLSearchParams(window.location.search).get("as"));
  }
  if (silent) return stop(() => void start());
  say(OPENING);
  let Root;
  try {
    ({ default: Root } = await import("./Root.tsx"));
  } catch {
    // A browser keeps a module that failed to load as failed: only a reload asks for it again.
    return stop(() => window.location.reload());
  }
  root.render(
    <StrictMode>
      <Root />
    </StrictMode>
  );
}

void start();
