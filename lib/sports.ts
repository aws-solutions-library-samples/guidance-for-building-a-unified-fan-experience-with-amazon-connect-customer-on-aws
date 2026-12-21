// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'node:fs';
import * as path from 'node:path';

/** Every sport pack this sample ships. Each one deploys the same three journey shapes. */
export const SPORTS = ['cricket', 'rugby', 'football'] as const;
export type Sport = (typeof SPORTS)[number];

/**
 * The sport packs a deployment includes, from `-c sports=rugby,cricket` or FAN360_SPORTS. Empty means
 * every pack. Order follows SPORTS, so the same selection always synthesizes the same templates.
 */
export function selectSports(value: string | undefined): Sport[] {
  if (value === undefined || value.trim() === '' || value.trim() === 'all') return [...SPORTS];
  const asked = value.split(',').map((s) => s.trim()).filter(Boolean);
  const unknown = asked.filter((s) => !(SPORTS as readonly string[]).includes(s));
  if (unknown.length) throw new Error(`Unknown sport ${unknown.join(', ')}; choose from ${SPORTS.join(', ')}`);
  return SPORTS.filter((s) => asked.includes(s));
}

/** Profile attribute name to the values a segment accepts. */
export type Audience = Record<string, string[]>;

export interface EmailContent {
  readonly subject: string;
  readonly body: string;
  /** A short label above the headline, for example "Membership renewal". */
  readonly eyebrow?: string;
  /** The headline. May use Connect message variables such as {{Attributes.Customer.FirstName}}. */
  readonly headline?: string;
  /** Label and value rows shown as a details panel. */
  readonly details?: ReadonlyArray<readonly [string, string]>;
  /** The button label. The sample links to a reserved example.com address. */
  readonly cta?: string;
}

interface JourneyBase {
  /** Short, stable identifier. Resource names are `<sport>-<slug>`. */
  readonly slug: string;
  readonly name: string;
  readonly description: string;
  /** The demo fan (1, 2 or 3) the send segment is limited to. */
  readonly hero: number;
}

/** A segment-driven email on a schedule. */
export interface ScheduledJourney extends JourneyBase {
  readonly audience: Audience;
  readonly email: EmailContent;
}

/** An email started by a Customer Profiles event trigger on a FanEvent object. */
export interface EventJourney extends JourneyBase {
  readonly eventType: string;
  /** The synthetic event the send command ingests for the demo fan. */
  readonly sample: { readonly item_id: string; readonly value: string };
  readonly email: EmailContent;
}

/** A segment snapshot pushed through the bounded push lane with a Predictive Insights pick. */
export interface PushJourney extends JourneyBase {
  readonly audience: Audience;
  readonly title: string;
  readonly bodyPrefix: string;
  /** Which catalog items the recommender may choose from. */
  readonly candidates: { readonly category: string; readonly namePrefix?: string };
}

export interface SportPack {
  readonly id: Sport;
  readonly displayName: string;
  readonly competition: string;
  readonly season?: string;
  readonly notice?: string;
  readonly clubs: ReadonlyArray<{ id: string; name: string; venue: string }>;
  readonly merch: readonly string[];
  readonly experiences: readonly string[];
  readonly journeys: {
    readonly scheduled: ScheduledJourney;
    readonly event: EventJourney;
    readonly push: PushJourney;
  };
}

export interface CatalogItem {
  readonly item_id: string;
  readonly category: string;
  readonly name: string;
  readonly club: string;
  readonly venue: string;
}

const PACKS_DIR = path.join(__dirname, '..', '..', 'sports');

export function loadPack(sport: Sport): SportPack {
  const pack = JSON.parse(fs.readFileSync(path.join(PACKS_DIR, `${sport}.json`), 'utf8')) as SportPack;
  if (pack.id !== sport) throw new Error(`sports/${sport}.json has id ${pack.id}`);
  return pack;
}

const slug = (value: string) => value.toLowerCase().replace(/ /g, '-');

/** The catalog the generator writes. Mirrors items_for() in data-generator/generate.py. */
export function catalogItems(pack: SportPack): CatalogItem[] {
  const items: CatalogItem[] = [];
  for (const club of pack.clubs) {
    for (const opponent of pack.clubs) {
      if (opponent.id === club.id) continue;
      items.push({ item_id: `FIX-${club.id}-v-${opponent.id}`.slice(0, 60), category: 'fixture',
        name: `${club.name} v ${opponent.name}`, club: club.id, venue: club.venue });
    }
  }
  for (const club of pack.clubs) {
    for (const merch of pack.merch) {
      items.push({ item_id: `MER-${club.id}-${slug(merch)}`.slice(0, 60), category: 'merchandise',
        name: `${club.name} ${merch}`, club: club.id, venue: '' });
    }
    for (const experience of pack.experiences) {
      items.push({ item_id: `EXP-${club.id}-${slug(experience)}`.slice(0, 60), category: 'experience',
        name: `${experience}, ${club.name}`, club: club.id, venue: club.venue });
    }
  }
  return items;
}

/** Catalog item IDs the push journey lets Predictive Insights choose from. */
export function pushCandidates(pack: SportPack): string[] {
  const { category, namePrefix } = pack.journeys.push.candidates;
  return catalogItems(pack)
    .filter((item) => item.category === category && (!namePrefix || item.name.startsWith(namePrefix)))
    .map((item) => item.item_id);
}

/** `cricket` -> `Cricket`, for construct IDs. */
export function title(sport: Sport): string {
  return sport.charAt(0).toUpperCase() + sport.slice(1);
}
