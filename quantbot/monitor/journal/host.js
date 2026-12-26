// The journal inside the app. app.js talks to window.claude.use(name); here the same names are served by the
// app's Supabase project, with the session the member already has in the app (same site, same storage).
{
  const AUTH = /*__AUTH__*/null;
  const OPEN = false;
  const load = (src, sri) => new Promise((ok, bad) => { const s = document.createElement('script'); s.integrity = sri; s.crossOrigin = 'anonymous'; s.src = src; s.onload = ok; s.onerror = bad; document.head.append(s); });
  const boot = AUTH ? (async () => {
    await load('https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.45.4/dist/umd/supabase.js', 'sha384-0w2KAL2YHP6wKOkUDzkCDGgVvfmHnj02DHeQ6XcHOgTfFsGyonKOpShMH1x6nk9o');
    const sb = window.supabase.createClient(AUTH.url, AUTH.anon, { auth: { persistSession: true, autoRefreshToken: true } }), s = (await sb.auth.getSession()).data.session;
    // until the journal opens to members only the owner may use it; everyone else goes back to the app
    if (!OPEN && s?.user.app_metadata?.role !== 'owner') { location.replace('../'); return new Promise(() => {}); }
    // two-step sign-in is on and the code was not given yet: the app asks for it
    const al = s ? (await sb.auth.mfa.getAuthenticatorAssuranceLevel()).data : null;
    if (al && al.nextLevel === 'aal2' && al.currentLevel !== 'aal2') { location.replace('../'); return new Promise(() => {}); }
    return s ? { sb, uid: s.user.id } : null;
  })().catch(() => null) : Promise.resolve(null);
  const fail = e => { throw { code: /fetch|network/i.test(e?.message || '') || +e?.status >= 500 ? 'unavailable' : 'invalid_argument', message: 'db' }; };
  const db = ({ sb, uid }) => ({ collection: () => ({
    doc: id => ({
      set: async data => { const { error } = await sb.from('journal_docs').upsert({ user_id: uid, id, data, updated_at: new Date().toISOString() }); if (error) fail(error); },
      delete: async () => { const { error } = await sb.from('journal_docs').delete().eq('user_id', uid).eq('id', id); if (error) fail(error); }
    }),
    onSnapshot(next, bad) {
      let last = 0, dead = false;
      const read = async () => { last = Date.now(); const rows = []; for (let i = 0; ; i += 1000) { const { data, error } = await sb.from('journal_docs').select('id,data').eq('user_id', uid).order('id').range(i, i + 999); if (error) throw error; rows.push(...data); if (data.length < 1000) break; } if (!dead) next({ metadata: { fromCache: false }, docs: rows.map(r => ({ id: r.id, data: () => r.data })) }); };
      read().catch(e => { if (!dead) bad?.(e); });
      const back = () => { if (document.visibilityState === 'visible' && Date.now() - last > 60000) read().catch(() => {}); };   // another device may have written
      document.addEventListener('visibilitychange', back); return () => { dead = true; document.removeEventListener('visibilitychange', back); };
    }
  }) });
  const brokers = ({ sb }) => ({ call: async body => {
    const { data, error } = await sb.functions.invoke('brokers', { body });
    if (!error) return data; let j = {}; try { j = await error.context.json(); } catch { } throw { code: j.error || 'broker_down', info: j.info || '' };
  } });
  const downloads = () => ({ save: async ({ filename, data }) => { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([data])); a.download = filename; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 9000); } });
  if (AUTH) window.claude = { inApp: true, use: async n => { if (n === 'downloads') return downloads(); const x = await boot; return !x ? null : n === 'db' ? db(x) : n === 'user' ? { id: async () => x.uid } : n === 'brokers' ? brokers(x) : null; } };
}
