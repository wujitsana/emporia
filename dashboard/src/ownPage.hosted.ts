/**
 * ownPage.ts for the two Hermes builds (the dashboard tab, the Desktop page), where the page is Hermes's: the same
 * names, and nothing behind them. It is what ownPage.ts does there anyway (`OWN_PAGE` is false inside Hermes); the
 * builds swap it in so the bundles a reviewer reads hold no code for the host page's address, history or title.
 * ownPage.test.ts keeps the two files' names the same.
 */
export const OWN_PAGE: boolean = false;

export function pageSearch(): string {
  return "";
}

export function pageHash(): string {
  return "";
}

export function replacePageHash(next: string): void {
  void next;
}

export function pushPageHash(next: string): boolean {
  void next;
  return false;
}

export function setPageHash(next: string): void {
  void next;
}

export function onPageHashChange(fn: () => void): () => void {
  void fn;
  return () => undefined;
}

export function pageHasHistory(): boolean {
  return false;
}

export function pageBack(): void {}

export function reloadPageAs(viewer: string | null): void {
  void viewer;
}

export function setPageTitle(title: string): void {
  void title;
}
