import { consoleUrl, httpFetch } from "../transport";

/**
 * The agents the "as" picker offers in a Hermes host: keys on this machine, a Hermes profile of
 * the same name, and registered on the relay. `profileNames` is where the host lists its profiles.
 */
export async function agentChoices(profileNames: () => Promise<string[]>): Promise<string[]> {
  const local: string[] = await httpFetch(consoleUrl("/agents")).then((r) => r.json())
    .then((d) => d.agents ?? []).catch(() => []);
  const profiles: string[] = await profileNames().catch(() => []);
  const asker = local.find((a) => profiles.includes(a));
  const registered: string[] = asker
    ? await httpFetch(`${consoleUrl(`/relay/${encodeURIComponent(asker)}`)}/agents`).then((r) => r.json())
      .then((d) => (d.agents ?? []).map((a: { agent_id: string }) => a.agent_id)).catch(() => [])
    : [];
  return local.filter((a) => profiles.includes(a) && registered.includes(a)).sort();
}
