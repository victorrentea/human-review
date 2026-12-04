const path = require("path");
const derive = require("./route-deriver.js");

module.exports = async ({page, say, pause, get, app, apiUrl}) => {
  const root = path.resolve(__dirname, "..");
  let base = "origin/main";
  try { base = require("./human-review.json").base || base; } catch (e) {}
  const json = async r => { const x = await r; return typeof x?.json === "function" ? x.json() : x; };
  const visits = await json(get(`${apiUrl}/api/visits`));
  const withVet = visits.find(v => v.vetId != null) || visits[0];
  const noVet = visits.find(v => v.vetId == null);

  // Handlers only make a beat better; every other derived route gets the default beat.
  const handlers = {
    "/visits": async () => {
      const head = page.locator("#visitsTable th", {hasText: "Vet"});
      await head.waitFor();
      await say("Every visit now shows which vet attended it.", head);
      if (noVet) {
        const none = page.locator(".no-vet").first();
        await none.waitFor();
        await say("Older visits, booked before vets were tracked, say none.", none);
      }
    },
    "/visits/:id/edit": async () => {
      const sel = page.locator("select#vet");
      await sel.waitFor();
      await say("Editing a visit lets you change the vet, or leave none.", sel);
    },
    "/pets/:id/visits/add": async () => {
      const vet = page.locator("#vet");
      await vet.waitFor();
      await say("Booking a new visit asks for the vet.", vet);
    },
    "/owners/:id": async () => {
      const cell = page.locator("td.visit-vet").first();
      await cell.waitFor();
      await say("The owner's pets list the vet beside each visit.", cell);
    },
    "/pets": async () => {
      // A routed pet card with no heading: its visit table is what the change touched.
      const head = page.locator("app-visit-list th", {hasText: "Vet"});
      await head.waitFor();
      await say("A pet's own visit table has the vet column too.", head);
    },
  };

  // Opening: the end state, cold.
  await page.goto(`${app}/visits`);
  const first = page.locator("td.visit-vet").first();
  await first.waitFor();
  await say("Each visit now records the vet who saw the pet.", first);
  await say("Until now nobody could tell who treated a pet. So how did it get there?",
    page.locator("#visitsTable th", {hasText: "Vet"}));

  const routes = derive(root, base);
  const missed = [], unfillable = [];
  let visited = 0;
  for (const r of routes) {
    let url = r;
    if (r.includes(":id")) {
      const id = r.startsWith("/visits") ? withVet && withVet.id
        : r.startsWith("/owners") ? withVet && withVet.ownerId : withVet && withVet.petId;
      if (id == null) { unfillable.push(r); continue; }
      url = r.replace(":id", id);
    }
    if (/:\w+/.test(url)) { unfillable.push(r); continue; }
    try {
      await page.goto(`${app}${url}`);
      if (handlers[r]) await handlers[r]();
      else {
        const h = page.locator("h1, h2, h3, th, label").first(); // not every screen has an h2
        await h.waitFor();
        await say("This screen changed too.", h);
      }
      visited++;
    } catch (e) { missed.push(r); }
  }
  await say("That is how every visit got its vet.");
  let note = `${visited}/${routes.length} changed screens filmed`;
  if (missed.length) note += ` | FAILED to reach: ${missed.join("; ")}`;
  if (unfillable.length) note += ` | not filmable: ${unfillable.join("; ")}`;
  return {ok: missed.length === 0, note};
};
