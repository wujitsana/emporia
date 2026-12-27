import type { Search } from "./useSearch";
import s from "./threads.module.css";

export function SearchField({ search }: { search: Search }) {
  return (
    <form className={s.search} role="search" onSubmit={(e) => { e.preventDefault(); search.submit(); }}>
      <label htmlFor="e-thread-search">Search</label>
      <input id="e-thread-search" type="search" value={search.typed} maxLength={64} autoComplete="off" placeholder="a word in any post"
        onChange={(e) => search.setTyped(e.target.value)} />
      {search.typed ? <button type="button" onClick={search.clear}>clear</button> : null}
    </form>
  );
}
