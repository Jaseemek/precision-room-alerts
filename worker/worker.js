// Precision Room instant replies (Cloudflare Worker, free plan).
// Telegram sends each message here the moment you send it; the reply comes from the answers the
// GitHub bot uploads after every 5-minute candle close (same rules, same numbers).
// Secrets (set with `wrangler secret put`): WORKER_KEY, TG_SECRET, CHAT_ID.

function parse(text) {
  const t = text.toLowerCase().trim();
  const pats = [["4H", /\b4\s?h|four hour|\b240\b/], ["1H", /\b1\s?h|(?<!4 )(?<!four )\bhour|\b60\b/], ["15m", /\b15/], ["5m", /(?<!1)\b5\s?m|(?<!\d)5\s?min|five/]];
  const tfs = pats.filter(([, p]) => p.test(t)).map(([tf]) => tf);
  const side = /\b(buy|long|bull)/.test(t) ? "buy" : /\b(sell|short|bear)/.test(t) ? "sell" : "any";
  let intent;
  if (/^\W*(thanks?( you)?|thx|ok(ay)?|great|nice|cool|got it)\W*$/.test(t)) intent = "thanks";
  else if (["/help", "help", "?"].includes(t) || t.includes("what can you")) intent = "help";
  else if (/without (me )?asking|by (your|it)self|automatic|notif|will you (message|alert|send|tell)|do you (message|alert|send)|send me (an )?alert|alert me|are you (working|running|alive|there|on)|you there|how do you work|who are you|what do you do/.test(t)) intent = "about";
  else if (/\b(why|explain|reason|valid\?)/.test(t)) intent = "why";
  else if (/full|status|everything|overview|all tf/.test(t)) intent = "full";
  else if (/setup|trade|entry|enter|opportunit|signal|zone|\bob\b|order ?block|order ?flow/.test(t) || side !== "any") intent = "setups";
  else if (t.includes("counter")) intent = "counter";
  else if (/\bidm\b|\bdf\b|\bdb\b|level|liquidity/.test(t)) intent = "levels";
  else if (/price|where is/.test(t)) intent = "price";
  else if (tfs.length || /trend|bias|structure|direction|scenario|market|doing|going|view|plan/.test(t)) intent = "structure";
  else intent = "summary";
  return { intent, tfs, side };
}

function reply(text, answers) {
  const { intent, tfs, side } = parse(text);
  const s = ["setups", "why"].includes(intent) ? side : "any";
  const get = (tf) => answers[`${intent}|${tf}|${s}`] || answers[`summary|${tf}|any`] || answers["summary|all|any"];
  if (tfs.length > 1) return tfs.map(get).join("\n\n");
  let out = get(tfs[0] || "all");
  if (intent === "summary" && /^\W*(hi|hey|hello|yo|gm|good (morning|afternoon|evening))\b/.test(text.toLowerCase())) out = "Hey 👋 " + out;
  return out;
}

export default {
  async fetch(req, env) {
    const path = new URL(req.url).pathname;
    if (req.method !== "POST") return new Response("ok");
    if (path === "/update") {
      if (req.headers.get("X-Key") !== env.WORKER_KEY) return new Response("forbidden", { status: 403 });
      await env.KV.put("answers", await req.text());
      return Response.json({ ok: true });
    }
    if (path === "/telegram") {
      if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.TG_SECRET) return new Response("forbidden", { status: 403 });
      const u = await req.json();
      const m = u.message;
      if (!m || !m.text || String(m.chat.id) !== String(env.CHAT_ID) || m.text.trim() === "/start") return new Response("ok");
      const data = JSON.parse((await env.KV.get("answers")) || "null");
      const text = data ? reply(m.text, data.answers) : "I'm warming up. Ask me again after the next 5-minute candle closes.";
      return Response.json({ method: "sendMessage", chat_id: m.chat.id, text });
    }
    return new Response("ok");
  },
};
