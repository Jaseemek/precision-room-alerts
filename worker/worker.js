// Precision Room instant replies (Cloudflare Worker, free plan).
// Telegram sends each message here the moment you send it; the reply comes from the answers the
// GitHub bot uploads after every 5-minute candle close (same rules, same numbers).
// Secrets (set with `wrangler secret put`): WORKER_KEY, TG_SECRET, CHAT_ID, TELEGRAM_TOKEN (to update the buttons).

import { PERSONA, METHOD } from "./mentor.js";

// ───────────── The mentor: free-text replies from Workers AI (free plan: about 10,000 neurons a day) ─────────────
const MODELS = ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/meta/llama-3.1-8b-instruct-fast"];

function liveChart(data) {
  const a = data.answers || {};
  const when = new Date(data.t).toLocaleString("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", hour: "2-digit", minute: "2-digit" });
  const now = new Date().toLocaleString("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const parts = [`Time now: ${now} IST. Last 5m close: ${when} IST. Gold ${data.price}.`];
  for (const k of ["full|all|any", "setups|all|any", "counter|all|any", "levels|all|any"]) if (a[k]) parts.push(a[k]);
  const open = Object.values(data.cards || {}).filter((c) => OPEN.includes(c.stage));
  if (open.length) parts.push("Open setup cards: " + open.map((c) => `${c.label} (${c.stage}) entry ${fmt(c.entry)} SL ${fmt(c.sl)} TP ${fmt(c.tp)}`).join("; "));
  return parts.join("\n\n").slice(0, 9000);
}

async function mentor(text, data, user, env) {
  const hist = JSON.parse((await env.KV.get("chat")) || "[]").slice(-8);
  const mine = Object.values(data.cards || {}).filter((c) => user[c.id] === "in" && OPEN.includes(c.stage)).map((c) => c.label);
  const system = `${PERSONA}\n\n${METHOD}\n\nLIVE CHART (from the bot, the only source of prices):\n${liveChart(data)}` +
    (mine.length ? `\n\nThe trader told you they're in: ${mine.join(", ")}.` : "");
  const messages = [{ role: "system", content: system }, ...hist, { role: "user", content: text }];
  for (const model of MODELS) {
    try {
      const r = await env.AI.run(model, { messages, max_tokens: 350, temperature: 0.6 });
      const out = String(r.response || "").trim();
      if (out) {
        hist.push({ role: "user", content: text }, { role: "assistant", content: out });
        await env.KV.put("chat", JSON.stringify(hist.slice(-8)), { expirationTtl: 6 * 3600 });
        return out;
      }
    } catch (e) { console.log("mentor", model, String(e)); }
  }
  return null;
}

function parse(text) {
  const t = text.toLowerCase().trim();
  const pats = [["1D", /\bdaily|\b1\s?d\b|\bd1\b|\bday\b/], ["4H", /\b4\s?h|four hour|\b240\b/], ["1H", /\b1\s?h|(?<!4 )(?<!four )\bhour|\b60\b/], ["15m", /\b15/], ["5m", /(?<!1)\b5\s?m|(?<!\d)5\s?min|five/]];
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

// ───────────── Setup cards: taps, "I'm in", "how's my trade" ─────────────
const fmt = (p) => p.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const OPEN = ["ready", "entry"];
const RE_IN = /\b(i'?m|i am|am|we'?re|got) in\b|\bin (the|this|that|a) trade\b|\bentered\b|\btook (it|the trade|this|that|the entry)\b|\bi'?m (long|short)\b/;
const RE_OUT = /\b(i'?m|i am|am) out\b|\bclosed (it|the trade|my trade)\b|\bexited\b|\bout of (the|this|my) trade\b/;
const RE_MINE = /\bmy (trade|position)s?\b|how('?s| is| are) (my|the) trades?\b|\btrade status\b|\bin (profit|loss)\b/;

function kb(c, user) {
  const why = { text: "❓ Why", callback_data: `why|${c.id}` };
  if (!OPEN.includes(c.stage) || user === "skip") return { inline_keyboard: [[why]] };
  if (user === "in") return { inline_keyboard: [[{ text: "🚪 I'm out", callback_data: `out|${c.id}` }, why]] };
  return { inline_keyboard: [[{ text: "✅ I'm in", callback_data: `in|${c.id}` }, { text: "🙈 Skip", callback_data: `skip|${c.id}` }, why]] };
}

async function tgCall(env, method, params) {
  if (!env.TELEGRAM_TOKEN) return null;
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/${method}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(params) });
  return r.json().catch(() => null);
}

function inText(c) {
  return `Got it ✅ I'm tracking your ${c.label}.\nEntry ${fmt(c.entry)} · SL ${fmt(c.sl)} · TP ${fmt(c.tp)}\n` +
    (c.stage === "ready" ? `Price hasn't reached the entry yet; I'll tell you when it does, then at halfway, TP and SL.`
                         : `I'll message you at halfway, TP and SL.`);
}

function moveText(c, price) {
  const diff = c.d * (price - c.entry);
  const toTp = c.d * (c.tp - price);
  const r = Math.abs(c.entry - c.sl) || 1;
  if (c.stage === "ready") return `⏳ ${c.label}: waiting for the entry ${fmt(c.entry)} (price ${fmt(price)}).`;
  const sign = diff >= 0 ? "+" : "−";
  return `${diff >= 0 ? "🟢" : "🔴"} ${c.label}: price ${fmt(price)}, ${sign}${fmt(Math.abs(diff))} from entry (${sign}${(Math.abs(diff) / r).toFixed(1)}R). ` +
    `${fmt(Math.max(toTp, 0))} to TP ${fmt(c.tp)} · SL ${fmt(c.sl)}.`;
}

function pick(cards, text) {
  const t = text.toLowerCase();
  const pats = [["1D", /\bdaily|\b1\s?d\b|\bd1\b/], ["4H", /\b4\s?h|four hour/], ["1H", /\b1\s?h|(?<!4 )\bhour/], ["15m", /\b15/], ["5m", /(?<!1)\b5\s?m|five/]];
  const tf = (pats.find(([, p]) => p.test(t)) || [])[0];
  const side = /\b(buy|long)/.test(t) ? 1 : /\b(sell|short)/.test(t) ? -1 : 0;
  return Object.entries(cards).map(([id, c]) => ({ id, ...c }))
    .filter((c) => OPEN.includes(c.stage) && (!tf || c.tf === tf) && (!side || c.d === side))
    .sort((a, b) => b.created - a.created);
}

async function cardMessage(text, data, user, env) {
  const t = text.toLowerCase();
  const cards = data.cards || {};
  const mine = Object.entries(cards).map(([id, c]) => ({ id, ...c })).filter((c) => user[c.id] === "in" && OPEN.includes(c.stage));
  if (RE_OUT.test(t)) {
    if (!mine.length) return { text: "You're not in any trade I'm tracking." };
    for (const c of mine) {
      user[c.id] = "out";
      if (c.mid) await tgCall(env, "editMessageReplyMarkup", { chat_id: env.CHAT_ID, message_id: c.mid, reply_markup: kb(c, "out") });
    }
    await env.KV.put("user", JSON.stringify(user));
    return { text: `OK, I stopped tracking ${mine.map((c) => c.label).join(" and ")}.` };
  }
  if (RE_IN.test(t)) {
    const open = pick(cards, text).filter((c) => user[c.id] !== "in");
    if (!open.length) {
      return { text: mine.length ? `You're already in: ${mine.map((c) => c.label).join(", ")}. Ask "how's my trade?" anytime.`
        : "I don't have an open setup right now. When the next one comes, tap ✅ I'm in under it and I'll track it for you." };
    }
    if (open.length > 1) {
      return { text: "Which one are you in?", reply_markup: { inline_keyboard: open.slice(0, 6).map((c) => [
        { text: `${c.label} · entry ${fmt(c.entry)}`, callback_data: `in|${c.id}` }]) } };
    }
    const c = open[0];
    user[c.id] = "in";
    await env.KV.put("user", JSON.stringify(user));
    if (c.mid) await tgCall(env, "editMessageReplyMarkup", { chat_id: env.CHAT_ID, message_id: c.mid, reply_markup: kb(c, "in") });
    return { text: inText(c) };
  }
  if (RE_MINE.test(t)) {
    if (!mine.length) return { text: "You're not in any trade I'm tracking. Tap ✅ I'm in under a setup and I'll follow it with you." };
    return { text: mine.map((c) => moveText(c, data.price)).join("\n") + `\n(last 5m close ${new Date(data.t).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" })})` };
  }
  return null;
}

// ───── Members: anyone can ask to join with /start; you approve them; approved members get the daily brief ─────
const getSubs = async (env) => JSON.parse((await env.KV.get("subs")) || "{}");
const putSubs = (env, s) => env.KV.put("subs", JSON.stringify(s));
const who = (u) => [u.first_name, u.last_name].filter(Boolean).join(" ") + (u.username ? ` (@${u.username})` : "");

async function memberMessage(m, env) {
  const subs = await getSubs(env);
  const id = String(m.chat.id);
  const me = subs[id];
  const t = (m.text || "").trim().toLowerCase();
  if (t === "/stop") {
    if (me) { delete subs[id]; await putSubs(env, subs); }
    return "You've left Precision Room. Send /start anytime to ask to join again.";
  }
  if (!me) {
    subs[id] = { name: who(m.from || {}), status: "pending", t: Date.now() };
    await putSubs(env, subs);
    await tgCall(env, "sendMessage", { chat_id: env.CHAT_ID, text: `🆕 Join request\n${subs[id].name}\nid ${id}`,
      reply_markup: { inline_keyboard: [[{ text: "✅ Approve", callback_data: `sub_ok|${id}` }, { text: "❌ Reject", callback_data: `sub_no|${id}` }]] } });
    return "👋 Welcome to Precision Room.\nYour request to join is sent. Once you're approved you'll get the daily XAUUSD top-down brief here.";
  }
  if (me.status === "pending") return "⏳ Your request is still waiting for approval.";
  if (me.status === "approved") return "✅ You're in. The daily XAUUSD brief arrives here after 12:00 IST each trading day. Send /stop to leave.";
  return "Sorry, access isn't open for you right now.";
}

async function ownerCommand(text, env) {
  const t = text.trim();
  if (/^\/users\b/i.test(t)) {
    const subs = await getSubs(env);
    const rows = Object.entries(subs);
    if (!rows.length) return "No members yet. Share the bot's link; people press Start and you approve them here.";
    const line = ([id, s]) => `• ${s.name || "?"} · id ${id}`;
    const by = (st) => rows.filter(([, s]) => s.status === st);
    return [`✅ Approved (${by("approved").length})`, ...by("approved").map(line), "", `⏳ Pending (${by("pending").length})`, ...by("pending").map(line),
      "", "Remove someone: /remove <id>"].join("\n");
  }
  const rm = t.match(/^\/remove\s+(-?\d+)/i);
  if (rm) {
    const subs = await getSubs(env);
    if (!subs[rm[1]]) return "No member with that id.";
    const name = subs[rm[1]].name;
    delete subs[rm[1]];
    await putSubs(env, subs);
    return `Removed ${name}. They no longer get the brief.`;
  }
  return null;
}

async function onMemberTap(q, act, id, env) {
  const subs = await getSubs(env);
  const s = subs[id];
  if (!s) {
    await tgCall(env, "answerCallbackQuery", { callback_query_id: q.id, text: "That request is gone." });
    return null;
  }
  s.status = act === "sub_ok" ? "approved" : "rejected";
  await putSubs(env, subs);
  await tgCall(env, "answerCallbackQuery", { callback_query_id: q.id, text: act === "sub_ok" ? "Approved ✅" : "Rejected" });
  await tgCall(env, "editMessageText", { chat_id: q.message.chat.id, message_id: q.message.message_id,
    text: `${act === "sub_ok" ? "✅ Approved" : "❌ Rejected"}: ${s.name}\nid ${id}` });
  if (act === "sub_ok") {
    await tgCall(env, "sendMessage", { chat_id: id, text: "🎉 You're approved! You'll get the daily XAUUSD top-down brief here after 12:00 IST each trading day. Send /stop to leave." });
  }
  return null;
}

async function onTap(q, env) {
  const [act, id] = String(q.data || "").split("|");
  if (act === "sub_ok" || act === "sub_no") return onMemberTap(q, act, id, env);
  const data = JSON.parse((await env.KV.get("answers")) || "{}");
  const c0 = (data.cards || {})[id];
  if (!c0) {
    await tgCall(env, "answerCallbackQuery", { callback_query_id: q.id, text: "This setup is no longer tracked." });
    return null;
  }
  const c = { id, ...c0 };
  const user = JSON.parse((await env.KV.get("user")) || "{}");
  const chat_id = q.message.chat.id;
  const under = { message_id: q.message.message_id, allow_sending_without_reply: true };
  if (act === "why") {
    await tgCall(env, "answerCallbackQuery", { callback_query_id: q.id });
    return { method: "sendMessage", chat_id, text: c.why_text || "No details stored.", reply_parameters: under };
  }
  if (act === "in" || act === "out" || act === "skip") {
    user[id] = act;
    await env.KV.put("user", JSON.stringify(user));
    const toast = { in: "✅ Tracking it", out: "Stopped tracking", skip: "Skipped 👍" }[act];
    await tgCall(env, "answerCallbackQuery", { callback_query_id: q.id, text: toast });
    if (c.mid) await tgCall(env, "editMessageReplyMarkup", { chat_id, message_id: c.mid, reply_markup: kb(c, act) });
    if (act === "in") return { method: "sendMessage", chat_id, text: inText(c), reply_parameters: { message_id: c.mid || q.message.message_id, allow_sending_without_reply: true } };
    if (act === "out") return { method: "sendMessage", chat_id, text: `OK, I stopped tracking your ${c.label}.` };
    return null;
  }
  await tgCall(env, "answerCallbackQuery", { callback_query_id: q.id });
  return null;
}

export default {
  async fetch(req, env, ctx) {
    const path = new URL(req.url).pathname;
    if (req.method !== "POST") return new Response("ok");
    if (path === "/update") {
      if (req.headers.get("X-Key") !== env.WORKER_KEY) return new Response("forbidden", { status: 403 });
      await env.KV.put("answers", await req.text());
      return Response.json({ ok: true });
    }
    if (path === "/state") {
      // the alert run reads back what it sent before, plus your taps (in / out / skip)
      if (req.headers.get("X-Key") !== env.WORKER_KEY) return new Response("forbidden", { status: 403 });
      const data = JSON.parse((await env.KV.get("answers")) || "{}");
      const user = JSON.parse((await env.KV.get("user")) || "{}");
      const subs = Object.entries(await getSubs(env)).filter(([, s]) => s.status === "approved").map(([id]) => id);
      return Response.json({ keep: data.keep || {}, user, subs });
    }
    if (path === "/ask") {
      // test the mentor without Telegram (same key as /update); does not save to the chat history
      if (req.headers.get("X-Key") !== env.WORKER_KEY) return new Response("forbidden", { status: 403 });
      const data = JSON.parse((await env.KV.get("answers")) || "{}");
      const user = JSON.parse((await env.KV.get("user")) || "{}");
      const said = await mentor(await req.text(), data, user, { ...env, KV: { get: (k) => env.KV.get(k), put: async () => {} } });
      return Response.json({ said });
    }
    if (path === "/telegram") {
      if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.TG_SECRET) return new Response("forbidden", { status: 403 });
      const u = await req.json();
      if (u.callback_query) {
        const q = u.callback_query;
        if (!q.message || String(q.message.chat.id) !== String(env.CHAT_ID)) return new Response("ok");
        const out = await onTap(q, env);
        return out ? Response.json(out) : new Response("ok");
      }
      const m = u.message;
      if (!m || !m.text) return new Response("ok");
      if (String(m.chat.id) !== String(env.CHAT_ID)) {
        if (m.chat.type !== "private") return new Response("ok");
        return Response.json({ method: "sendMessage", chat_id: m.chat.id, text: await memberMessage(m, env) });
      }
      if (m.text.trim() === "/start") return new Response("ok");
      const cmd = await ownerCommand(m.text, env);
      if (cmd) return Response.json({ method: "sendMessage", chat_id: m.chat.id, text: cmd });
      const data = JSON.parse((await env.KV.get("answers")) || "null");
      if (!data) return Response.json({ method: "sendMessage", chat_id: m.chat.id, text: "I'm warming up. Ask me again after the next 5-minute candle closes." });
      const user = JSON.parse((await env.KV.get("user")) || "{}");
      const card = await cardMessage(m.text, data, user, env);
      if (card) return Response.json({ method: "sendMessage", chat_id: m.chat.id, ...card });
      if (!env.AI || m.text.trim().toLowerCase() === "/quick") {
        return Response.json({ method: "sendMessage", chat_id: m.chat.id, text: reply(m.text, data.answers) });
      }
      // the mentor answers in the background (Telegram doesn't wait); the instant rule-based answer is the fallback
      ctx.waitUntil((async () => {
        await tgCall(env, "sendChatAction", { chat_id: m.chat.id, action: "typing" });
        const said = await mentor(m.text, data, user, env);
        await tgCall(env, "sendMessage", { chat_id: m.chat.id, text: said || reply(m.text, data.answers) });
      })());
      return new Response("ok");
    }
    return new Response("ok");
  },
};
