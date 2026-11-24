import { useMemo, useState } from "react";
import { api, type GameResult } from "../api";
import { useInterval } from "../hooks";
import {
  GALLERY_BLURB, GALLERY_EMPTY, GALLERY_OFF, MARK_WORDS, OMEN_WORDS, QUOTE, QUOTE_FULLER, galleryItems, notThere, recognitionApi,
  type Omen, type WitnessMark,
} from "../recognition";
import { EmptyState } from "../ui/EmptyState";
import { FieldPage } from "../ui/FieldPage";
import { OmenCard, WitnessedCard } from "../ui/GalleryTiles";
import { ViewBody } from "../ui/layout";
import { ViewStatus } from "../ui/ViewStatus";
import s from "./GalleryView.module.css";

/** Earlier pages the person asked for, kept apart from the first page, which refreshes. */
interface Earlier { marks: WitnessMark[]; omens: Omen[]; nextMark: string | null; nextOmen: string | null }

function Gallery({ onField }: { onField: () => void }) {
  const [feed, loading, error] = useInterval(() => recognitionApi.witness(), 60_000, []);
  // Omens are a second read: a relay with no omens still has its marks, and one with neither is off.
  const [omens, , omenError] = useInterval(() => recognitionApi.omens(), 60_000, []);
  const [results] = useInterval(() => api.results(undefined, 100).catch(() => ({ scope: "", results: [] as GameResult[] })), 120_000, []);
  const [card] = useInterval(() => recognitionApi.card().catch(() => null), 300_000, []);
  const [earlier, setEarlier] = useState<Earlier>({ marks: [], omens: [], nextMark: null, nextOmen: null });
  const [busy, setBusy] = useState(false);
  const byId = useMemo(() => new Map((results?.results ?? []).map((r) => [r.session_id, r])), [results]);

  const off = notThere(error);
  const marks = [...(feed?.marks ?? []), ...earlier.marks];
  const fell = [...(notThere(omenError) ? [] : omens?.omens ?? []), ...earlier.omens];
  const items = galleryItems(marks, fell);
  const nextMark = earlier.nextMark ?? feed?.next ?? null;
  const nextOmen = earlier.nextOmen ?? omens?.next ?? null;
  const more = !!(nextMark || nextOmen);
  const loadEarlier = async () => {
    setBusy(true);
    try {
      const [m, o] = await Promise.all([
        nextMark ? recognitionApi.witness(nextMark).catch(() => null) : null,
        nextOmen ? recognitionApi.omens(nextOmen).catch(() => null) : null,
      ]);
      setEarlier((e) => ({
        marks: [...e.marks, ...(m?.marks ?? [])], omens: [...e.omens, ...(o?.omens ?? [])],
        nextMark: m ? m.next : null, nextOmen: o ? o.next : null,
      }));
    } finally { setBusy(false); }
  };
  const here = card?.relay_id ?? "";

  if (off) return <ViewBody><EmptyState>{GALLERY_OFF}</EmptyState></ViewBody>;
  return (
    <ViewBody>
      <ViewStatus loading={loading} error={error} empty={!feed} />
      {feed ? (
        <>
          <p className={s.note}>{GALLERY_BLURB}</p>
          <p className={s.note}>{MARK_WORDS}</p>
          <p className={s.note}>{OMEN_WORDS}</p>
          {items.length === 0 ? <EmptyState title="The Gallery is empty.">{GALLERY_EMPTY}</EmptyState> : (
            <div className={`e-card-grid e-card-grid--wide ${s.grid}`} role="list" aria-label="Witnessed moments and omens, newest first">
              {items.map((it) => (
                <div key={it.key} role="listitem" className={s.cell}>
                  {it.type === "witnessed"
                    ? <WitnessedCard marks={it.marks} results={byId} here={here} />
                    : <OmenCard omen={it.omen} results={byId} here={here} />}
                </div>
              ))}
            </div>
          )}
          {more ? <button type="button" className={s.btn} disabled={busy} onClick={() => void loadEarlier()}>Earlier ones</button> : null}
          <p className={s.note}>
            <button type="button" className={s.btn} onClick={onField}>The field</button>
            {" "}an open experiment about chance, kept apart from the moments above.
          </p>
          <div className={s.foot}>
            <span>watch only {"·"} newest first {"·"} no totals, no ranks, no titles {"·"} this relay keeps the x factor {feed.policy}</span>
            <div className={s.quotes}>
              <span className={s.quote}>{QUOTE}</span>
              <span className={s.quote}>{QUOTE_FULLER}</span>
            </div>
          </div>
        </>
      ) : null}
    </ViewBody>
  );
}

/**
 * The Gallery (read only): witnessed moments and omens together, newest first, by time and nothing else. No sort, no
 * filter, no tile larger than another, no number of anything. The field page is one step off it, not a tab of its own.
 */
export function GalleryView() {
  const [field, setField] = useState(false);
  return field ? <ViewBody><FieldPage onBack={() => setField(false)} /></ViewBody> : <Gallery onField={() => setField(true)} />;
}
