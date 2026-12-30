// @vitest-environment jsdom
import { act, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { useDismiss } from "./useDismiss";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Menu() {
  const wrap = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(true);
  useDismiss(open, wrap, () => setOpen(false));
  return <main><div ref={wrap}>{open && <button className="item">Item</button>}</div><p className="outside">x</p></main>;
}

afterEach(() => document.body.replaceChildren());

// The Hermes tab draws the app in a closed shadow root, where the path a window listener reads ends at the host.
it.each(["closed", "open", "none"] as const)("a press inside keeps the menu, one outside closes it (shadow root: %s)", async (mode) => {
  const host = document.body.appendChild(document.createElement("div"));
  const place = mode === "none" ? host : host.attachShadow({ mode });
  const box = place.appendChild(document.createElement("div"));
  const root = createRoot(box);
  await act(async () => root.render(<Menu />));
  const press = (el: Element) => act(async () => { el.dispatchEvent(new Event("pointerdown", { bubbles: true, composed: true })); });
  await press(box.querySelector(".item")!);
  expect(box.querySelector(".item")).not.toBeNull();
  await press(box.querySelector(".outside")!);
  expect(box.querySelector(".item")).toBeNull();
  await act(async () => root.unmount());
});
