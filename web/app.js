// Twiggy Genie web app. No framework and no build step: this file is what the browser runs.

// --- small helpers -------------------------------------------------------------------------
/** Build an element. Text always goes in as text, never as HTML, so nothing from a server can inject markup. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== "list") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const ICONS = {
  leaf: '<path d="M3 21C1.500 9 9 2.500 22 2.500 22 15 15 22.500 3 21z" fill="currentColor"/><path d="M4 20 18 6.500" stroke="#f6c026" stroke-width="2"/>',
  ok: '<path d="m4 12.500 5 5L20 6.500" fill="none" stroke="currentColor" stroke-width="3"/>',
  refused: '<path d="m5 5 14 14M19 5 5 19" fill="none" stroke="currentColor" stroke-width="3"/>',
  running: '<path d="M12 3a9 9 0 1 0 9 9" fill="none" stroke="currentColor" stroke-width="3"/>',
  mic: '<rect x="9" y="2" width="6" height="12" rx="3" fill="currentColor"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4" fill="none" stroke="currentColor" stroke-width="2"/>',
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = ICONS[name]; // constant strings from the table above
  return svg;
}

const rupees = (n) => "₹" + Number(n).toLocaleString("en-IN");
const words = (s) => s.replaceAll("_", " ");
const mark = (type) => el("span", { className: `mark ${type}`, role: "img", ariaLabel: { veg: "Veg", egg: "Contains egg", nonveg: "Non-veg" }[type] });
const wordmark = () => el("div", { className: "wordmark" }, icon("leaf"), el("span", {}, "Twiggy Genie"));

async function api(path, { method = "GET", body } = {}) {
  const reply = await fetch("/api" + path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body),
  });
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw Object.assign(new Error(data.message || "Twiggy did not respond. Try again."), { code: data.error, status: reply.status });
  return data;
}

/** Read a server-sent event stream from a fetch() response. */
async function* events(reply) {
  const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop();
    for (const part of parts) {
      const event = part.match(/^event: (.*)$/m)?.[1];
      const data = part.match(/^data: (.*)$/m)?.[1];
      if (event) yield { event, data: JSON.parse(data) };
    }
  }
}

// --- state ------------------------------------------------------------------------------------
const app = document.getElementById("app");
const dialog = document.getElementById("dialog");
let me, options, log, input, side, cartBar, sendButton;
let busy = false, speakReplies = false;
const cards = new Map(); // order id -> its card in the chat

start();
async function start() {
  try {
    options = await api("/options");
    me = await api("/me").catch((e) => { if (e.status === 401) return null; throw e; });
    me ? showApp() : showWelcome();
  } catch (error) {
    app.replaceChildren(el("div", { className: "slip" }, el("h2", {}, "Twiggy is waking up"),
      el("p", {}, "The free server sleeps when nobody uses it. This can take a minute."),
      el("button", { className: "primary", onclick: () => location.reload() }, "Try again")));
  }
  app.ariaBusy = "false";
}

// --- welcome, sign up, log in ----------------------------------------------------------------------
function showWelcome(mode = "signup") {
  const problem = el("p", { className: "problem", role: "alert" });
  const run = (action) => async (event) => {
    event?.preventDefault();
    problem.textContent = "";
    try { await action(event?.target); me = await api("/me"); showApp(); }
    catch (error) { problem.textContent = error.message; }
  };
  const guest = run(() => api("/auth/guest", { method: "POST" }));
  const credentials = (isNew) => [
    field("Email", el("input", { name: "email", type: "email", required: true, autocomplete: "email" }), "wide"),
    field("Password", el("input", { name: "password", type: "password", required: true, minLength: isNew ? 8 : 1, autocomplete: isNew ? "new-password" : "current-password" }), "wide", isNew && "At least 8 characters"),
  ];
  const signUp = el("form", { className: "slip", onsubmit: run((form) => api("/auth/signup", { method: "POST", body: { ...readProfile(form), email: form.email.value, password: form.password.value } })) },
    el("h2", {}, "Create your account"),
    el("div", { className: "fields" }, credentials(true), profileFields({ city: "Bengaluru", diet: "veg", allergens: [] })),
    problem, el("div", { className: "actions" }, el("button", { className: "primary" }, "Create account"),
      el("button", { className: "link", type: "button", onclick: () => showWelcome("login") }, "I have an account")));
  const logIn = el("form", { className: "slip", onsubmit: run((form) => api("/auth/login", { method: "POST", body: { email: form.email.value, password: form.password.value } })) },
    el("h2", {}, "Log in"), el("div", { className: "fields" }, credentials(false)), problem,
    el("div", { className: "actions" }, el("button", { className: "primary" }, "Log in"),
      el("button", { className: "link", type: "button", onclick: () => showWelcome("signup") }, "Create an account")));

  app.replaceChildren(el("div", { className: "welcome" },
    el("section", { className: "pitch" }, wordmark(),
      el("div", {}, el("h1", {}, "Say what you feel like eating"),
        el("p", { className: "lead" }, "Genie finds it, keeps to your diet and allergies, and always checks with you before it orders. Use it here, or from Claude, Cursor and any other MCP assistant.")),
      el("div", { className: "sample" },
        el("p", { className: "said user" }, "Something spicy under ₹300 in 30 minutes, no peanuts, I'm vegetarian"),
        el("p", { className: "said" }, "I've added Mysore Masala Dosa from Sweet Corner 85. The total is ₹272, arriving in about 20 minutes. Shall I place the order?")),
      el("div", { className: "actions" }, el("button", { className: "primary", onclick: guest }, "Try it as a guest"),
        el("span", { className: "notice" }, "Vegetarian, no peanuts, in Bengaluru. You can change this."))),
    el("section", { className: "account leaf" }, mode === "login" ? logIn : signUp)));
}

function field(label, control, className = "", hint) {
  return el("label", { className: `field ${className}` }, label, control, hint && el("small", {}, hint));
}

function select(name, choices, value) {
  return el("select", { name }, choices.map(([v, text]) => el("option", { value: v, selected: v === value }, text)));
}

function profileFields(p) {
  const areaSelect = (city) => select("area", options.areas[city].map((a) => [a, a]), p.area);
  let area = areaSelect(p.city);
  const city = select("city", Object.keys(options.areas).map((c) => [c, c]), p.city);
  city.addEventListener("change", () => { const next = areaSelect(city.value); area.replaceWith(next); area = next; });
  return [
    field("Name", el("input", { name: "name", required: true, maxLength: 80, value: p.name || "", autocomplete: "name" })),
    field("Diet", select("diet", [["veg", "Vegetarian"], ["jain", "Jain"], ["eggetarian", "Eggetarian"], ["nonveg", "Non-veg"]], p.diet)),
    field("City", city), field("Area", area),
    field("Address", el("input", { name: "address", maxLength: 200, value: p.address || "", autocomplete: "street-address", placeholder: "Flat, building, street" }), "wide"),
    el("fieldset", { className: "field wide" }, el("legend", {}, "Allergies"), el("div", { className: "ticks" }, options.allergens.map((a) =>
      el("label", {}, el("input", { type: "checkbox", name: "allergens", value: a, checked: p.allergens.includes(a) }), words(a))))),
    field("Usual budget per order", el("input", { name: "budget", type: "number", min: 50, max: 100000, value: p.budget ?? "", placeholder: "No limit" }), "wide", "In rupees. Genie tells you when an order goes above it."),
  ];
}

function readProfile(form) {
  return {
    name: form.name.value || form.elements.name.value, city: form.elements.city.value, area: form.elements.area.value,
    address: form.elements.address.value, diet: form.elements.diet.value,
    allergens: [...form.querySelectorAll("[name=allergens]:checked")].map((c) => c.value),
    budget: form.elements.budget.value ? Number(form.elements.budget.value) : null,
  };
}

/** End this session (a guest's too) and go back to the welcome screen. */
async function leave() {
  await api("/auth/logout", { method: "POST" });
  location.reload();
}

// --- the main screen -----------------------------------------------------------------------------------
async function showApp() {
  cards.clear();
  log = el("div", { className: "log", role: "log", ariaLive: "polite" });
  input = el("input", { name: "message", placeholder: "What would you like to eat?", ariaLabel: "Message Genie", autocomplete: "off", maxLength: 1000 });
  sendButton = el("button", { className: "primary" }, "Send");
  side = el("aside", { className: "side leaf", ariaLabel: "Your cart" });
  cartBar = el("button", { className: "cartbar", onclick: () => side.classList.add("open") });
  const mic = micButton();
  app.replaceChildren(el("div", { className: "shell" },
    el("header", { className: "top" }, wordmark(), el("nav", {},
      el("button", { className: "link", onclick: newChat }, "New chat"),
      el("button", { className: "link", onclick: showConnect }, "Connect an assistant"),
      el("button", { className: "link", onclick: showProfile }, "Profile"),
      el("button", { className: "link", onclick: leave }, me.email ? "Log out" : "Sign up or log in"))),
    el("section", { className: "talk" }, log, el("div", { className: "composer" },
      el("form", { onsubmit: (e) => { e.preventDefault(); send(input.value); } }, input, mic || el("span"), sendButton),
      el("div", { className: "under" }, el("span", {}, "Genie never orders without your yes."),
        "speechSynthesis" in window && el("label", {}, el("input", { type: "checkbox", checked: speakReplies, onchange: (e) => { speakReplies = e.target.checked; speechSynthesis.cancel(); } }), "Read replies aloud")))),
    side, cartBar));
  const [cart, chat, history] = await Promise.all([api("/cart"), api("/chat"), api("/orders")]);
  drawCart(cart);
  for (const m of chat.messages) add(el("p", { className: `said ${m.role}` }, tidy(m.content)));
  const live = history.orders[0];
  if (live && !["DELIVERED", "CANCELLED"].includes(live.status)) showOrder(live, false);
  if (!chat.messages.length) greet();
  input.focus();
}

async function greet() {
  const box = add(el("div", { className: "hello" }, el("h2", {}, `Hello ${me.name.split(" ")[0]}, what would you like to eat?`)));
  const s = await api("/suggestions").catch(() => null);
  if (!s) return;
  const sky = s.weather ? `It's ${s.weather} in ${me.city} and time for ${s.meal}.` : `It's time for ${s.meal} in ${me.city}.`;
  box.append(el("p", {}, sky + (s.dishes.length ? " A few ideas that suit you:" : "")));
  const chips = [...s.dishes];
  if (s.usual) chips.unshift(`My usual from ${s.usual.restaurant}`);
  showChips([...chips, "Something spicy under 300"]);
}

async function newChat() {
  if (busy) return;
  await api("/chat", { method: "DELETE" });
  log.replaceChildren();
  greet();
}

function add(node) {
  log.append(node);
  log.scrollTop = log.scrollHeight;
  return node;
}

const tidy = (text) => text.replaceAll("**", "");

function showChips(labels) {
  add(el("div", { className: "chips" }, labels.map((label) =>
    el("button", { className: "chip" + (/^yes/i.test(label) ? " yes" : ""), onclick: () => send(label) }, label))));
}

// --- one message ------------------------------------------------------------------------------------------
async function send(text) {
  text = text.trim();
  if (!text || busy) return;
  busy = sendButton.disabled = true;
  input.value = "";
  window.speechSynthesis?.cancel();
  log.querySelectorAll(".chips").forEach((c) => c.remove()); // old choices no longer apply
  add(el("p", { className: "said user" }, text));

  let trace, bubble, full = "";
  const calls = new Map();
  try {
    const reply = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: text }) });
    if (!reply.ok) throw new Error((await reply.json()).message);
    for await (const { event, data } of events(reply)) {
      if (event === "text") {
        // Text after a tool call starts a new paragraph below the trace.
        if (!bubble) bubble = add(el("p", { className: "said" }));
        full += data.text;
        bubble.textContent = tidy((bubble.raw = (bubble.raw || "") + data.text)).trimStart();
      } else if (event === "tool") {
        if (data.status === "running") {
          if (!trace || bubble) { trace = add(el("div", { className: "trace" })); bubble = null; }
          const row = el("details", {});
          calls.set(data.n, { row, data });
          trace.append(row);
        }
        const call = calls.get(data.n);
        Object.assign(call.data, data);
        drawCall(call.row, call.data);
      } else if (event === "cart") drawCart(data);
      else if (event === "preview") { add(previewCard(data)); bubble = null; }
      else if (event === "order") { showOrder(data); bubble = null; }
      else if (event === "chips") showChips(data.chips);
      else if (event === "notice") add(el("p", { className: "notice" }, data.text));
      else if (event === "error") add(el("p", { className: "problem" }, data.message));
      log.scrollTop = log.scrollHeight;
    }
    speak(full);
  } catch (error) {
    add(el("p", { className: "problem", role: "alert" },
      // fetch() throws a TypeError, with a message only a developer would understand, when the server is unreachable.
      error instanceof TypeError || !error.message ? "I can't reach Twiggy right now. Check your cart, then try again." : error.message));
  } finally {
    busy = sendButton.disabled = false;
    input.focus();
  }
}

function drawCall(row, { name, args, status, summary }) {
  row.className = status;
  row.replaceChildren(
    el("summary", {}, icon(status), el("span", {}, el("b", {}, words(name)), summary ? " " + summary : "")),
    el("pre", {}, JSON.stringify(args, null, 1)));
}

function previewCard(p) {
  return el("section", { className: "card", ariaLabel: "Order preview" },
    el("h3", {}, p.restaurant),
    p.items.map((i) => el("div", { className: "row" }, el("span", {}, mark(i.veg_type), `${i.quantity} × ${i.name}`), el("span", {}, rupees(i.line_total)))),
    el("div", { className: "row total" }, el("span", {}, "Total"), el("span", {}, rupees(p.total))),
    el("p", { className: "facts" }, `To ${p.deliver_to}, in about ${p.eta_minutes} minutes`),
    p.warnings.map((w) => el("p", { className: "warn" }, w)));
}

// --- live tracking --------------------------------------------------------------------------------------------
const STEPS = [["PLACED", "Placed"], ["ACCEPTED", "Accepted"], ["PREPARING", "Cooking"], ["OUT_FOR_DELIVERY", "On the way"], ["DELIVERED", "Delivered"]];
const NEWS = { ACCEPTED: "accepted your order.", PREPARING: "started cooking.", OUT_FOR_DELIVERY: "handed your food to the rider. It's on the way.", DELIVERED: "order delivered. Enjoy your meal!" };

function showOrder(order, moveDown = true) {
  let card = cards.get(order.order_id);
  if (!card) {
    card = { node: el("section", { className: "card", ariaLabel: `Order ${order.order_id}` }), status: null };
    cards.set(order.order_id, card);
    follow(order.order_id, card);
  }
  if (moveDown || !card.node.isConnected) add(card.node);
  drawOrder(card, order);
}

function drawOrder(card, order) {
  card.status = order.status;
  const at = STEPS.findIndex(([s]) => s === order.status);
  card.node.replaceChildren(
    el("div", { className: "row" }, el("h3", {}, order.restaurant), el("span", { className: "facts" }, order.order_id)),
    el("p", {}, order.items.map((i) => `${i.quantity} × ${i.name}`).join(", ") + `, ${rupees(order.total)}`),
    order.status === "CANCELLED" ? el("p", { className: "warn" }, "Cancelled")
      : el("ol", { className: "steps" }, STEPS.map(([s, label], i) => el("li", { className: i < at || order.status === "DELIVERED" ? "done" : i === at ? "now" : "" }, label))),
    order.can_cancel && el("div", { className: "actions" }, el("button", { className: "quiet", onclick: () => send("Cancel my order") }, "Cancel order")));
}

/** The server pushes each status change over SSE; we update the card and post a line in the chat. */
function follow(orderId, card) {
  const source = new EventSource(`/api/orders/${orderId}/stream`);
  source.addEventListener("status", (e) => {
    const order = JSON.parse(e.data);
    const news = card.status && card.status !== order.status && NEWS[order.status];
    drawOrder(card, order);
    if (news) add(el("p", { className: "said" }, order.status === "DELIVERED" ? `Your ${order.restaurant} ${news}` : `${order.restaurant} ${news}`));
    if (["DELIVERED", "CANCELLED"].includes(order.status)) source.close();
  });
}

// --- the ticket --------------------------------------------------------------------------------------------------
function drawCart(cart) {
  const change = (item, quantity) => async () => {
    try { drawCart(await api(`/cart/items/${item.dish_id}`, { method: "PUT", body: { quantity } })); }
    catch (error) { drawCart({ ...cart, message: error.message }); }
  };
  const l = cart.limits;
  const limits = [l.diet && `${l.diet} only`, ...l.allergens.map((a) => `no ${words(a)}`), l.max_total && `up to ${rupees(l.max_total)}`].filter(Boolean);
  side.replaceChildren(
    el("div", { className: "ticket" },
      el("h2", {}, cart.restaurant || "Your cart is empty"),
      !cart.items.length && el("p", {}, "Tell Genie what you'd like, and it will appear here."),
      cart.items.map((i) => el("div", { className: "line" },
        el("div", { className: "name" }, mark(i.veg_type), el("span", {}, i.name)),
        el("div", { className: "row" },
          el("div", { className: "qty" },
            el("button", { onclick: change(i, i.quantity - 1), ariaLabel: `One less ${i.name}` }, "−"), el("span", {}, i.quantity),
            el("button", { onclick: change(i, i.quantity + 1), ariaLabel: `One more ${i.name}` }, "+")),
          el("span", {}, rupees(i.line_total))))),
      cart.items.length > 0 && el("div", { className: "row total" }, el("span", {}, "Total"), el("span", {}, rupees(cart.total))),
      cart.eta_minutes && el("p", { className: "facts" }, `Arrives in about ${cart.eta_minutes} minutes`),
      cart.message && el("p", { className: "warn", role: "alert" }, cart.message),
      [...cart.problems.map((p) => `This can't be ordered: ${p}.`), ...cart.warnings].map((w) => el("p", { className: "warn" }, w)),
      limits.length > 0 && el("p", { className: "limits" }, `For this order: ${limits.join(", ")}`),
      cart.items.length > 0 && el("div", { className: "actions" },
        el("button", { className: "primary", onclick: () => { side.classList.remove("open"); send("Preview my order"); } }, "Preview order"),
        el("button", { className: "link", onclick: async () => drawCart(await api("/cart", { method: "DELETE" })) }, "Empty cart"))),
    el("div", { className: "rules" }, el("h3", {}, "Always applied"),
      el("p", {}, `${{ veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian", nonveg: "Non-veg" }[me.diet]}. ` +
        (me.allergens.length ? `Nothing with ${me.allergens.map(words).join(", ")}. ` : "No allergies set. ") +
        `Delivering to ${me.area}, ${me.city}.`)),
    el("div", { className: "actions closecart", style: "margin-top:20px" }, el("button", { className: "primary", onclick: () => side.classList.remove("open") }, "Back to chat")));
  cartBar.replaceChildren(el("span", {}, cart.items.length ? `${cart.item_count} in cart` : "Cart is empty"), el("span", {}, cart.items.length ? rupees(cart.total) : ""));
}

// --- dialogs ----------------------------------------------------------------------------------------------------------
const closeButton = () => el("button", { className: "quiet", type: "button", onclick: () => dialog.close() }, "Close");

function showProfile() {
  const problem = el("p", { className: "problem", role: "alert" });
  dialog.replaceChildren(el("form", { className: "slip", onsubmit: async (event) => {
    event.preventDefault();
    try {
      me = await api("/me", { method: "PUT", body: readProfile(event.target) });
      drawCart(await api("/cart"));
      dialog.close();
    } catch (error) { problem.textContent = error.message; }
  } }, el("h2", {}, "Your profile"), el("div", { className: "fields" }, profileFields(me)), problem,
    el("div", { className: "actions" }, el("button", { className: "primary" }, "Save profile"), closeButton(),
      el("button", { className: "link", type: "button", onclick: leave }, "Log out"))));
  dialog.showModal();
}

function showConnect() {
  const body = el("div", { className: "slip" }, el("h2", {}, "Order from any assistant"),
    el("p", {}, "Twiggy is an MCP server. Create a token, then add it to Claude Desktop, Cursor or MCP Inspector. The assistant gets your diet, allergies and address rules, and still needs your yes to order."),
    el("div", { className: "actions" }, el("button", { className: "primary", onclick: create }, "Create token"), closeButton()));
  async function create() {
    const { token, url } = await api("/me/mcp-token", { method: "POST" });
    const config = { mcpServers: { twiggy: { command: "npx", args: ["-y", "mcp-remote", url, "--header", "Authorization:${TWIGGY_AUTH}"], env: { TWIGGY_AUTH: `Bearer ${token}` } } } };
    const cursor = { mcpServers: { twiggy: { url, headers: { Authorization: `Bearer ${token}` } } } };
    const block = (title, text) => [el("h3", {}, title), el("pre", {}, text), el("button", { className: "link", onclick: async (e) => { await navigator.clipboard.writeText(text); e.target.textContent = "Copied"; } }, "Copy")];
    body.replaceChildren(el("h2", {}, "Your token is ready"),
      el("p", {}, "It is shown only once. Creating a new one turns this one off."),
      ...block("Claude Desktop, in claude_desktop_config.json", JSON.stringify(config, null, 2)),
      ...block("Cursor, in .cursor/mcp.json", JSON.stringify(cursor, null, 2)),
      ...block("Anything else", `${url}\nAuthorization: Bearer ${token}`),
      el("div", { className: "actions" }, closeButton()));
  }
  dialog.replaceChildren(body);
  dialog.showModal();
}

// --- voice: the browser's own speech engines, nothing to install ------------------------------------------------------------
function micButton() {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return null; // Firefox has no speech recognition; typing still works
  const button = el("button", { className: "mic", type: "button", ariaLabel: "Speak your order", title: "Speak your order" }, icon("mic"));
  let listening = null;
  button.onclick = () => {
    if (listening) return listening.stop();
    window.speechSynthesis?.cancel();
    listening = new Recognition();
    listening.lang = "en-IN"; // Indian English also writes Hinglish in Latin letters, which Genie understands
    listening.interimResults = true;
    let final = "";
    listening.onresult = (e) => {
      const heard = [...e.results].map((r) => r[0].transcript).join("");
      input.value = heard;
      if (e.results[e.results.length - 1].isFinal) final = heard;
    };
    listening.onerror = (e) => { if (e.error === "not-allowed") add(el("p", { className: "problem" }, "Allow the microphone in your browser to speak your order.")); };
    listening.onend = () => { button.classList.remove("on"); listening = null; if (final) { turnOnSpeech(); send(final); } };
    button.classList.add("on");
    listening.start();
  };
  return button;
}

function turnOnSpeech() { // someone who speaks to Genie expects to hear it answer
  const box = document.querySelector(".under input");
  if (box && !box.checked) { box.checked = true; speakReplies = true; }
}

function speak(text) {
  if (!speakReplies || !text) return;
  const speech = new SpeechSynthesisUtterance(tidy(text).replaceAll("₹", "rupees "));
  speech.lang = "en-IN";
  speechSynthesis.speak(speech);
}
