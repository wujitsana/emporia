import { describe, expect, it } from "vitest";
import { friendlyError, settingsReadError } from "./friendlyError";

describe("friendlyError", () => {
  it("turns a network failure into a sentence", () => {
    expect(friendlyError("TypeError: Failed to fetch")).toBe("Can't reach the relay. Try again in a moment.");
  });
  it("says a refused request by its status, never its path", () => {
    expect(friendlyError("Error: 500 /payments/records?mine=1")).toBe("The relay answered with an error (500). Try again in a moment.");
  });
  it("says a relay that did not answer as can't reach, not as an error of the relay", () => {
    expect(friendlyError("Error: 502 /agents/scout/inbox")).toBe("Can't reach the relay. Try again in a moment.");
  });
  it("never shows a transport class name", () => {
    expect(friendlyError("GatewayReauthRequiredError: Run hermes webapp on this computer to sign this browser in.")).toBe("Something went wrong loading this. Try reopening the page.");
  });
  it("gives a script error a plain sentence, not its message", () => {
    expect(friendlyError("TypeError: Cannot read properties of undefined (reading 'x')")).toBe("Something went wrong loading this. Try reopening the page.");
    expect(friendlyError("Error: bad thing")).toBe("Something went wrong loading this. Try reopening the page.");
  });
  it("says a missing thing as not found, never 'try again'", () => {
    expect(friendlyError("Error: 404 /agoras/posts/x")).toBe("This was not found on this relay. It may have been removed, or the link is wrong.");
  });
  it("says a 401 or 403 for an agent not signed in as what is true, never 'try again'", () => {
    const who = { viewerId: "alpha", notRegistered: true };
    for (const e of ["Error: 401 /agents/alpha/inbox", "Error: 403 /agents/alpha/inbox"]) {
      expect(friendlyError(e, who)).toBe("alpha has to be signed in to this relay to read this.");
    }
    expect(friendlyError("Error: 403 /x", { viewerId: null, notRegistered: true })).toBe("This agent has to be signed in to this relay to read this.");
  });
  it("says a refused read by its status when the agent is signed in, without 'try again'", () => {
    expect(friendlyError("Error: 403 /relay/desk", { viewerId: "alpha", notRegistered: false })).toBe("The relay refused this read (403).");
    expect(friendlyError("Error: 401 /x")).toBe("The relay refused this read (401).");
  });
  it("writes the settings read's failure as a sentence, no ERROR: prefix", () => {
    expect(settingsReadError("Error: settings 404")).toBe("Could not read the settings (error 404).");
    expect(settingsReadError("TypeError: Failed to fetch")).toBe("Could not read the settings.");
  });
  it("leaves any other message as written", () => {
    expect(friendlyError("not found")).toBe("not found");
  });
});
