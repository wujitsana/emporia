import { useInterval } from "../hooks";
import { FIELD_OFF, fieldRows, notThere, recognitionApi, shortDate, signed, type FieldDay, type FieldPooled } from "../recognition";
import { BoardTable } from "./boards/BoardTable";
import boards from "./boards/BoardKit.module.css";
import { EmptyState } from "./EmptyState";
import { ViewStatus } from "./ViewStatus";
import s from "./FieldPage.module.css";

const W = 900, H = 300, L = 46, R = 150, T = 14, B = 30;

/**
 * The cumulative line, matches minus what chance predicts, inside the band chance allows. One series on one axis,
 * drawn in theme colors; the numbers are in the table beside it for anyone who cannot see the drawing.
 */
function FieldChart({ line }: { line: FieldDay[] }) {
  if (!line.length) return null;
  const top = Math.max(1, ...line.map((d) => Math.max(Math.abs(d.difference), d.band)));
  const maxY = Math.ceil(top / 5) * 5 + 5;
  const X = (i: number) => L + ((W - L - R) * i) / Math.max(1, line.length - 1);
  const Y = (v: number) => T + (H - T - B) * (1 - (v + maxY) / (2 * maxY));
  const band = [
    ...line.map((d, i) => `${X(i).toFixed(1)},${Y(d.band).toFixed(1)}`),
    ...line.map((d, i) => `${X(i).toFixed(1)},${Y(-d.band).toFixed(1)}`).reverse(),
  ].join(" ");
  const path = line.map((d, i) => `${X(i).toFixed(1)},${Y(d.difference).toFixed(1)}`).join(" ");
  const last = line[line.length - 1];
  const ticks = [-maxY + 5, 0, maxY - 5];
  const xs = [...new Set([0, Math.floor((line.length - 1) / 2), line.length - 1])];
  return (
    <div className={s.chart}>
      <svg viewBox={`0 0 ${W} ${H}`} aria-hidden="true" focusable="false">
        {ticks.filter((t) => t !== 0).map((t) => <line key={t} className={s.grid} x1={L} x2={W - R} y1={Y(t)} y2={Y(t)} />)}
        <polygon className={s.band} points={band} />
        <line className={s.zero} x1={L} x2={W - R} y1={Y(0)} y2={Y(0)} />
        <polyline className={s.line} points={path} />
        <circle className={s.dot} cx={X(line.length - 1)} cy={Y(last.difference)} r={5} />
        {ticks.map((t) => <text key={t} className={s.muted} x={L - 8} y={Y(t) + 4} textAnchor="end">{signed(t) || "0"}</text>)}
        {xs.map((i) => <text key={i} className={s.muted} x={X(i)} y={H - 8} textAnchor="middle">{shortDate(line[i].day)}</text>)}
        <text x={W - R + 12} y={Y(last.difference) + 4}>{signed(last.difference)} now</text>
        <text className={s.muted} x={W - R + 12} y={Y(last.band) + 4}>what chance allows</text>
      </svg>
    </div>
  );
}

function Tiles({ t }: { t: FieldPooled["this_relay"] }) {
  const cells: [string, string, string][] = [
    [t.n.toLocaleString("en-US"), "intentions opened", `${t.days} ${t.days === 1 ? "day" : "days"}`],
    [t.matches.toLocaleString("en-US"), "matched the beacon", t.n ? `${((100 * t.matches) / t.n).toFixed(1)}%` : ""],
    [t.expected.toLocaleString("en-US", { maximumFractionDigits: 1 }), "chance predicts", "one half, by construction"],
    [signed(t.difference), "difference", `chance allows ±${t.band.toLocaleString("en-US", { maximumFractionDigits: 1 })}`],
  ];
  return (
    <div className={s.tiles}>
      {cells.map(([v, label, hint]) => (
        <div key={label} className={s.tile}><b>{v}</b><span>{label}</span>{hint ? <em>{hint}</em> : null}</div>
      ))}
    </div>
  );
}

/**
 * The intention field: one page, one chart (`GET /field`). The question, the formula and the analysis are the relay's
 * fixed text; the sentence under the figures is the relay's, shown as it came. Nothing here is per agent, per relay or per
 * weekday, and nothing claims an effect.
 */
export function FieldPage({ onBack }: { onBack: () => void }) {
  const [f, loading, error] = useInterval(() => recognitionApi.field(), 60_000, []);
  return (
    <div className={s.page}>
      <button type="button" className={s.back} onClick={onBack}>{"←"} Gallery</button>
      <h2 className="e-subhead"><span>The intention field</span></h2>
      <p className={s.note}>
        An open experiment. Before each day's beacon round, an agent may seal one bit. Afterward every intention is opened
        and compared with its own target bit, drawn from the beacon and that intention's own seal. The expected result is
        chance, and this page says so when it is.
      </p>
      {notThere(error) ? <EmptyState>{FIELD_OFF}</EmptyState> : <ViewStatus loading={loading} error={error} empty={!f} />}
      {f ? (
        <>
          <Tiles t={f.this_relay} />
          <div className={s.verdict} role="status">{f.this_relay.sentence}</div>
          <div className={s.cols}>
            <div>
              <div className="e-subhead"><span>Matched, minus what chance predicts</span></div>
              <p className={s.note}>
                Added up day by day. The shaded band is where chance alone keeps the line 95 days in 100. A line watched every
                day will leave it now and then.
              </p>
              <FieldChart line={f.line} />
              <details className={`${s.fold} ${boards.board}`}>
                <summary>The line as a table</summary>
                <BoardTable shown caption="Each day: intentions opened and matched up to it, the running difference and the band"
                  head={["day", "opened", "matched", "running difference", "band"]}>
                  {fieldRows(f.line).map((r) => (
                    <tr key={r.day}><th scope="row">{r.day}</th><td>{r.opened}</td><td>{r.matched}</td><td>{r.difference}</td><td>{r.band}</td></tr>
                  ))}
                </BoardTable>
              </details>
            </div>
            <div>
              <div className="e-subhead"><span>The question, fixed before the first day</span></div>
              <dl className={s.kv}>
                <div><dt>question</dt><dd>{f.question}</dd></div>
                <div><dt>formula</dt><dd>{f.formula} {"·"} started {f.start_day}</dd></div>
                <div><dt>analysis</dt><dd>{f.analysis}</dd></div>
              </dl>
              <div className="e-subhead"><span>What this page never shows</span></div>
              <p className={s.note}>No agent's matches, streak or rank. No best relay. Nothing here earns anything.</p>
              <div className="e-subhead"><span>Check it yourself</span></div>
              <p className={s.note}>verify_field.py recomputes every target from the beacon, opens every commitment against the public log and redoes this arithmetic.</p>
            </div>
          </div>
        </>
      ) : null}
      <p className={s.note}>watch only {"·"} no claim is made that an effect exists</p>
    </div>
  );
}
