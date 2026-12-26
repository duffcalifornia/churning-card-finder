import type { BonusTier, Card, Currency, Program } from "../engine/types";

// Currencies that are not in the currency or program lists, with how to say them.
const OTHER_CURRENCIES: Record<string, string> = {
  "default-bank-points": "bank points",
  "frontier-bonus-miles": "Frontier miles",
  "miles-and-more": "Miles & More miles",
};

const n = (x: number): string => x.toLocaleString("en-US");

/** "Delta SkyMiles" already says miles, "Chase Ultimate Rewards" does not: add the unit only where it is missing. */
function withUnit(name: string, unit: string): string {
  return /miles|points/i.test(name) ? name : `${name} ${unit}`;
}

function currencyName(card: Card, currencies: Currency[], programs: Program[]): string {
  const id = card.currency ?? "";
  const program = programs.find((p) => p.id === id);
  if (program) return withUnit(program.name, program.kind === "airline" ? "miles" : "points");
  const currency = currencies.find((c) => c.id === id);
  if (currency?.name) return withUnit(currency.name, "points");
  return OTHER_CURRENCIES[id] ?? "points";
}

const nights = (count: number): string => `${count} free night award${count === 1 ? "" : "s"}`;
const cash = (dollars: number): string => `$${n(dollars)} statement credit or cash back`;

/** "A", "A and B" or "A, B and C". */
function list(items: string[]): string {
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** What an extra tier adds: "40,000", "$100" or "1 free night award", or several of them. The unit was said by the first tier. */
function tierAward(tier: BonusTier, pointsUnit: string): string {
  const parts: string[] = [];
  if (tier.points) parts.push(`${n(tier.points)}${pointsUnit}`);
  if (tier.cashBack) parts.push(`$${n(tier.cashBack)}`);
  if (tier.freeNights) parts.push(nights(tier.freeNights));
  return list(parts);
}

/**
 * An extra tier's spend reads three different ways depending on the issuer: "$1,000 more" (on top of the first tier's
 * spend), "$20,000 in total" (cumulative since opening, so only $16,000 beyond the first tier's $4,000), or "$500 at
 * Hotels by Wyndham" (a separate spend at one merchant). Saying "more" for all of them overstated the spend a person
 * needs (Aeroplan's 115,000-mile bonus takes $20,000 in total, not $24,000).
 */
function tierSpend(tier: BonusTier): string {
  const window = tier.windowMonths ? ` in ${tier.windowMonths} months` : "";
  if (tier.minSpend === undefined || tier.minSpend === null) return `more${window}`;
  const amount = `$${n(tier.minSpend)}`;
  if (tier.spendBasis === "total") return `${amount} in total${window}`;
  if (tier.spendBasis === "merchant" && tier.merchant) {
    return `${amount} ${/^[a-z]/.test(tier.merchant) ? "on" : "at"} ${tier.merchant}${window}`; // "on dining", "at Hotels by Wyndham"
  }
  return `${amount} more${window}`;
}

/**
 * The welcome bonus in words, one part per component (points or miles, cash, free nights, extra tiers). The parts are
 * meant to be joined with " + ".
 *
 * A bonus with extra tiers, however many, is one part phrased the way the offer itself reads: "Get A after spending B in
 * C months, then get an additional X after spending Y more in Z months". An "as high as" offer says "Up to" on its first
 * amount.
 */
export function describeBonus(card: Card, currencies: Currency[], programs: Program[]): string[] {
  const bonus = card.welcomeBonus;
  if (!bonus) return [];
  const spend = card.typicalMinSpend;
  const tiers = bonus.additionalTiers ?? [];

  if (spend && tiers.length > 0 && !bonus.ceiling) {
    const unit = currencyName(card, currencies, programs);
    const first: string[] = [];
    if (bonus.points) first.push(`${n(bonus.points)} ${unit}` + (bonus.displayedAsCash ? ` (advertised as $${n(bonus.displayedAsCash)})` : ""));
    if (bonus.cashBack) first.push(cash(bonus.cashBack));
    if (bonus.freeNights) first.push(nights(bonus.freeNights));
    const steps = tiers.map((t) => `then get an additional ${tierAward(t, bonus.points ? "" : ` ${unit}`)} after spending ${tierSpend(t)}`);
    return [`Get ${list(first)} after spending $${n(spend.amount)} in ${spend.months} months, ${steps.join(", ")}`];
  }

  const parts: string[] = [];
  const upTo = (text: string): string => (bonus.ceiling && parts.length === 0 ? `Up to ${text}` : text);

  if (bonus.points) {
    const unit = currencyName(card, currencies, programs);
    const advertised = bonus.displayedAsCash ? ` (advertised as $${n(bonus.displayedAsCash)})` : "";
    parts.push(upTo(`${n(bonus.points)} ${unit}`) + advertised);
  }
  if (bonus.cashBack) parts.push(upTo(cash(bonus.cashBack)));
  if (bonus.freeNights) parts.push(nights(bonus.freeNights));
  for (const t of tiers) {
    const extra = tierAward(t, bonus.points ? "" : " points");
    if (extra) parts.push(`plus ${extra} more with additional spending`);
  }
  return parts;
}
