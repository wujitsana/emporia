/** The screen in the dashboard's own frame, for a host that has no dashboard to show (yet). */
import { Screen, type ScreenProps } from "./Screen";

export function FramedScreen(props: ScreenProps) {
  return (
    <div className="e-app-shell e-dashboard-shell">
      <Screen {...props} />
    </div>
  );
}
