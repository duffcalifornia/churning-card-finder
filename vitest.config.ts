import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

/**
 * Guard: no test may depend on a live offer or fee.
 *
 * The daily refresh rewrites data/cards.json with whatever the banks advertise, so a test that expects "75,000 Aeroplan
 * miles" breaks the day the offer changes, with nothing wrong in the code. This runs every test a second time against
 * the same cards with every scraped figure changed. If a test passes as "live" and fails as "scrambled offers", it
 * reads a live figure: give it a fixed offer instead ({ ...realCard, welcomeBonus: {...} }).
 *
 * Which cards exist, and their rules, currencies and issuers, are not scraped; tests may name those.
 */
function scrambleOffers(): Plugin {
  return {
    name: "scramble-offers",
    enforce: "pre",
    transform(code, id) {
      if (!id.split("?")[0]!.endsWith("/data/cards.json")) return;
      const cards = JSON.parse(code);
      for (const c of cards) {
        if (typeof c.annualFee === "number") {
          c.annualFee += 37;
          c.firstYearFeeWaived = !c.firstYearFeeWaived;
        }
        const b = c.welcomeBonus;
        if (!b) continue;
        if (b.points) b.points = Math.round(b.points * 1.1) + 1000;
        if (b.cashBack) b.cashBack = Math.round(b.cashBack * 1.1) + 10;
        b.ceiling = !b.ceiling;
        if (b.additionalTiers?.length) delete b.additionalTiers;
        else b.additionalTiers = [{ ...(b.points ? { points: 7000 } : { cashBack: 70 }), minSpend: 9000, windowMonths: 12, spendBasis: "total" }];
        c.typicalMinSpend = { amount: (c.typicalMinSpend?.amount ?? 0) + 500, months: c.typicalMinSpend?.months ?? 3 };
      }
      return { code: JSON.stringify(cards), map: null };
    },
  };
}

export default defineConfig({
  plugins: [react()],
  test: {
    projects: [
      { extends: true, test: { name: "live" } },
      { extends: true, plugins: [scrambleOffers()], test: { name: "scrambled offers" } },
    ],
  },
});
