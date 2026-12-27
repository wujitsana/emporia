import type { Search } from "./useSearch";
import s from "./stoa.module.css";

export function SearchField({ search }: { search: Search }) {
  return (
    <form className={s.search} role="search" onSubmit={(e) => { e.preventDefault(); search.submit(); }}>
      <label htmlFor="e-stoa-search">Search</label>
      <input id="e-stoa-search" type="search" value={search.typed} maxLength={64} autoComplete="off" placeholder="a word in any post"
        onChange={(e) => search.setTyped(e.target.value)} />
      {search.typed ? <button type="button" onClick={search.clear}>clear</button> : null}
    </form>
  );
}
