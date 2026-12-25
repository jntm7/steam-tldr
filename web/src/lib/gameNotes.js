import { gameHref, monthName } from "./games.js";

// Counter-Strike 2 took over CS:GO's Steam page in September 2023; CS:GO later got a page of its own
const CS2 = 730;
const CSGO = 4465480;
const CS2_FIRST_FULL_MONTH = "2023-10";

// Reviews and percent positive over some months
function pooled(months) {
  const reviews = months.reduce((sum, month) => sum + month.reviews, 0);
  const positive = months.reduce((sum, month) => sum + (month.reviews * (month.pct_positive ?? 0)) / 100, 0);
  return { reviews, pct: (100 * positive) / reviews };
}

// A caveat about what a game's Steam page covers, as { title, before, link, href, after } with the other game's name as the link, or null for most games
export function gameNote(game, months) {
  if (game.appid === CS2) {
    const newer = months.filter((month) => month.start.slice(0, 7) >= CS2_FIRST_FULL_MONTH);
    const all = pooled(months);
    const cs2 = pooled(newer);
    return {
      title: "Includes CS:GO reviews.",
      before: "Counter-Strike 2 replaced ", link: "CS:GO", href: gameHref(CSGO),
      after: ` on this Steam page in September 2023, so about ${Math.round(100 * (1 - cs2.reviews / all.reviews))}% of these reviews are for the older game. Reviews since 2023 (CS2 release) are ${Math.round(cs2.pct)}% positive.`,
    };
  }
  if (game.appid === CSGO) {
    const first = months.find((month) => month.reviews > 0);
    return {
      title: "Newer than the original CS:GO.",
      before: `Steam lists the original 2012 release date, but this separate page is much newer: its reviews only start in ${monthName(first.start.slice(0, 7))}. Reviews from CS:GO's main years are counted under `,
      link: "Counter-Strike 2", href: gameHref(CS2), after: ".",
    };
  }
  return null;
}
