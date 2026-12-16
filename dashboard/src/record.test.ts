// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RelayError, forgetGone, isUnavailable, knownGone, recordState, refusedSocket, statusOf, useRecord } from "./record";

// One meaning of "this record is not there for this agent": 404 is gone, 403 is closed, anything else may be asked again.

describe("the classifier", () => {
  it("reads the status from a RelayError, an Error's message and a string, and from nothing else", () => {
    expect(statusOf(new RelayError(404, "/rooms/r1"))).toBe(404);
    expect(statusOf(new Error("403 /posts/p1"))).toBe(403);
    expect(statusOf("Error: 500 /payments/records?mine=1")).toBe(500);
    expect(statusOf("TypeError: Failed to fetch")).toBeNull();
    expect(statusOf("the page says 404 somewhere")).toBeNull();
    expect(statusOf(undefined)).toBeNull();
  });

  it("404 is gone, 403 is closed, the rest may retry", () => {
    expect(recordState(new RelayError(404, "/x"))).toBe("gone");
    expect(recordState(new RelayError(403, "/x"))).toBe("closed");
    for (const status of [401, 429, 500, 502, 503]) expect(recordState(new RelayError(status, "/x"))).toBe("retry");
    expect(recordState(new TypeError("Failed to fetch"))).toBe("retry");
    expect(isUnavailable(new RelayError(404, "/x"))).toBe(true);
    expect(isUnavailable(new RelayError(403, "/x"))).toBe(true);
    expect(isUnavailable(new RelayError(500, "/x"))).toBe(false);
  });

  it("keeps the text the string parsers read", () => {
    expect(new RelayError(404, "/posts/p1").message).toBe("404 /posts/p1");
    expect(String(new RelayError(404, "/posts/p1"))).toBe("Error: 404 /posts/p1");
  });

  it("a socket closed with 1008 is a refusal; a normal drop is not", () => {
    expect(refusedSocket(1008)).toBe(true);
    expect(refusedSocket(1006)).toBe(false);
    expect(refusedSocket(1000)).toBe(false);
  });
});

describe("useRecord", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); for (const id of ["a", "b", "c", "d", "e"]) forgetGone("thing", id); });
  const settle = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

  it("stops asking after a 404, clears what it held and says gone once", async () => {
    const read = vi.fn().mockResolvedValueOnce({ n: 1 }).mockRejectedValue(new RelayError(404, "/things/a"));
    const onGone = vi.fn();
    const { result } = renderHook(() => useRecord("thing", "a", read, { pollMs: 1_000, onGone }));
    await settle();
    expect(result.current).toEqual({ state: "ready", data: { n: 1 } });
    await settle(1_000);
    expect(result.current).toEqual({ state: "gone", data: null });
    const asked = read.mock.calls.length;
    await settle(60_000);
    expect(read.mock.calls.length).toBe(asked);
    expect(onGone).toHaveBeenCalledTimes(1);
  });

  it("a 403 stops it and clears the data, without calling onGone", async () => {
    const read = vi.fn().mockResolvedValueOnce("x").mockRejectedValue(new RelayError(403, "/things/b"));
    const onGone = vi.fn();
    const { result } = renderHook(() => useRecord("thing", "b", read, { pollMs: 1_000, onGone }));
    await settle(1_000);
    expect(result.current).toEqual({ state: "closed", data: null });
    await settle(30_000);
    expect(read).toHaveBeenCalledTimes(2);
    expect(onGone).not.toHaveBeenCalled();
  });

  it("a 500 keeps what it held and keeps asking", async () => {
    const read = vi.fn().mockResolvedValueOnce("kept").mockRejectedValueOnce(new RelayError(500, "/things/c")).mockResolvedValue("fresh");
    const { result } = renderHook(() => useRecord("thing", "c", read, { pollMs: 1_000 }));
    await settle();
    await settle(1_000);
    expect(result.current.data).toBe("kept");
    await settle(1_000);
    expect(result.current).toEqual({ state: "ready", data: "fresh" });
  });

  it("a second reader of an id already known gone does not ask, and a list that holds it again lets it ask", async () => {
    const read = vi.fn().mockRejectedValue(new RelayError(404, "/things/d"));
    renderHook(() => useRecord("thing", "d", read));
    await settle();
    expect(knownGone("thing", "d")).toBe(true);
    const second = renderHook(() => useRecord("thing", "d", read));
    await settle();
    expect(read).toHaveBeenCalledTimes(1);
    expect(second.result.current.state).toBe("gone");
    forgetGone("thing", "d");
    expect(knownGone("thing", "d")).toBe(false);
  });

  it("reads nothing for no id", async () => {
    const read = vi.fn();
    renderHook(() => useRecord("thing", null, read, { pollMs: 1_000 }));
    await settle(10_000);
    expect(read).not.toHaveBeenCalled();
  });
});
