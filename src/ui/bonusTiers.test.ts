import { describe, expect, it } from "vitest";
import { bonusValue } from "../engine/netValue";
import type { Card, Household, Valuations, WelcomeBonus } from "../engine/types";
import { describeBonus } from "./bonusText";

/** Offers come in any number of stages, paid in points, cash or free nights. Every one must be shown and valued. */
const card = (welcomeBonus: WelcomeBonus, extra: Partial<Card> = {}): Card => ({
  id: "x", name: "x", issuer: "citi", kind: "personal", recommendable: true, annualFee: 0, reportsToPersonal: true, verifiedOn: "2026-01-01",
  currency: "flat", typicalMinSpend: { amount: 3000, months: 3 }, welcomeBonus, ...extra,
});
const V: Valuations = { values: { flat: 1 }, freeNightCertificates: {} };
const text = (c: Card) => describeBonus(c, [], []);

describe("offers with several stages", () => {
  it("shows every stage, not only the second", () => {
    expect(text(card({
      points: 50000,
      additionalTiers: [
        { points: 25000, minSpend: 6000, windowMonths: 6, spendBasis: "total" },
        { points: 10000, minSpend: 12000, windowMonths: 12, spendBasis: "total" },
      ],
    }))).toEqual([
      "Get 50,000 points after spending $3,000 in 3 months, then get an additional 25,000 after spending $6,000 in total in 6 months, " +
      "then get an additional 10,000 after spending $12,000 in total in 12 months",
    ]);
  });

  it("shows everything a stage pays, and everything the first one pays", () => {
    expect(text(card({
      points: 150000, cashBack: 200,
      additionalTiers: [{ points: 150000, cashBack: 1000, minSpend: 120000, windowMonths: 4, spendBasis: "total" }],
    }))).toEqual([
      "Get 150,000 points and $200 statement credit or cash back after spending $3,000 in 3 months, " +
      "then get an additional 150,000 and $1,000 after spending $120,000 in total in 4 months",
    ]);
  });

  it("shows and values free nights in a later stage", () => {
    const c = card({ freeNights: 3, otherValue: 900, additionalTiers: [{ freeNights: 1, otherValue: 300, minSpend: 6000, windowMonths: 6, spendBasis: "total" }] });
    expect(text(c)).toEqual([
      "Get 3 free night awards after spending $3,000 in 3 months, then get an additional 1 free night award after spending $6,000 in total in 6 months",
    ]);
    const spends = (spend3Months: number): Household => ({
      maxAnnualFee: null, spend3Months, spend6Months: null, supplementalSpend3Months: null, bonusTypes: [], excludedPrograms: [],
    });
    expect(bonusValue(c, V, false, spends(3000))).toBe(1200); // $6,000 in 6 months
    expect(bonusValue(c, V, false, spends(2500))).toBe(900);
  });

  it("names the unit when only a later stage pays points, and says 'on' for a kind of spending", () => {
    expect(text(card({ cashBack: 200, additionalTiers: [{ points: 10000, minSpend: 500, windowMonths: 6, spendBasis: "merchant", merchant: "dining" }] }))).toEqual([
      "Get $200 statement credit or cash back after spending $3,000 in 3 months, then get an additional 10,000 points after spending $500 on dining in 6 months",
    ]);
  });
});
