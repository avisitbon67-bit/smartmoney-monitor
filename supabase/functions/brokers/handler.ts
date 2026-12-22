// What the "brokers" function does, apart from HTTP and the database client, so that it can be tested.
import { BrokerError, type Exec, type Fetch, flexReport, open, parseFlex, seal, Snap } from "./lib.ts";
export type Link = { broker: string; secret: string; synced_at: string | null; tried_at: string | null; error: string | null };
export interface Db {
  links(uid: string): Promise<Link[]>;
  saveLink(uid: string, broker: string, v: Partial<Link>): Promise<void>;
  drop(uid: string, broker: string): Promise<void>;
  execs(uid: string, broker: string): Promise<Exec[]>;
  saveExecs(uid: string, broker: string, e: Exec[], replace: boolean): Promise<void>;
}
export type Env = { master: string; snapId?: string; snapKey?: string; fetch?: Fetch; wait?: (ms: number) => Promise<void>; now?: () => number };
const GAP = 60_000;                       // one report a minute at most, per member and broker
export async function handle(db: Db, uid: string, b: Record<string, unknown>, env: Env) {
  const now = env.now ?? Date.now, iso = () => new Date(now()).toISOString(), snap = env.snapId && env.snapKey ? new Snap(env.snapId, env.snapKey, env.fetch) : null;
  const links = await db.links(uid), link = links.find((l) => l.broker === b.broker);
  const show = (ls: Link[]) => ls.map(({ broker, synced_at, error }) => ({ broker, synced_at, error }));
  const pull = async (broker: string, sec: Record<string, string>) => {
    if (broker === "ibkr") return parseFlex(await flexReport(sec.token, sec.query, env.fetch, env.wait));
    if (!snap) throw new BrokerError("not_ready"); return await snap.execs(uid, sec.userSecret);
  };
  const answer = async (broker: string, r: { skipped: number }) => ({ ok: true, synced_at: iso(), skipped: r.skipped, execs: await db.execs(uid, broker) });
  switch (b.action) {
    case "status": return { links: show(links), snap: !!snap };
    case "connect_ibkr": {
      const token = String(b.token ?? "").trim(), query = String(b.query ?? "").trim();
      if (!/^\d{10,40}$/.test(token)) throw new BrokerError("bad_token"); if (!/^\d{3,12}$/.test(query)) throw new BrokerError("bad_query");
      const old = links.find((l) => l.broker === "ibkr"); if (old?.tried_at && now() - Date.parse(old.tried_at) < 10_000) throw new BrokerError("busy");
      const r = await pull("ibkr", { token, query });            // saved only after the broker accepted it
      await db.saveLink(uid, "ibkr", { secret: await seal(env.master, uid, { token, query }), tried_at: iso(), synced_at: iso(), error: null });
      await db.saveExecs(uid, "ibkr", r.execs, false); return await answer("ibkr", r);
    }
    case "connect_snap": {
      if (!snap) throw new BrokerError("not_ready"); const old = links.find((l) => l.broker === "snap");
      let secret = old ? (await open(env.master, uid, old.secret)).userSecret as string : "";
      if (!secret) { secret = await snap.register(uid); await db.saveLink(uid, "snap", { secret: await seal(env.master, uid, { userSecret: secret }), error: null }); }
      return { url: await snap.login(uid, secret) };
    }
    case "sync": {
      if (!link) throw new BrokerError("not_connected");
      if (link.tried_at && now() - Date.parse(link.tried_at) < GAP) return { ok: true, recent: true, synced_at: link.synced_at, skipped: 0, execs: await db.execs(uid, link.broker) };
      await db.saveLink(uid, link.broker, { tried_at: iso() });
      try {
        const r = await pull(link.broker, await open(env.master, uid, link.secret));
        await db.saveExecs(uid, link.broker, r.execs, link.broker === "snap");      // SnapTrade ids can change, so its list replaces the old one
        await db.saveLink(uid, link.broker, { synced_at: iso(), error: null }); return await answer(link.broker, r);
      } catch (e) { await db.saveLink(uid, link.broker, { error: e instanceof BrokerError ? e.code : "server" }); throw e; }
    }
    case "disconnect": {
      if (!link) return { ok: true };
      if (link.broker === "snap") { if (!snap) throw new BrokerError("not_ready"); await snap.remove(uid); }
      await db.drop(uid, link.broker); return { ok: true };
    }
  }
  throw new BrokerError("bad_action");
}
