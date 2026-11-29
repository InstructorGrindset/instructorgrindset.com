// Zod mirrors of docs/map/ARCHITECTURE.md. Change the contract there first.
import { z } from '/map/vendor/zod/zod.mjs';
import { CERT_LEVELS } from './labels.js';

export const Confidence = z.enum(['published', 'reported', 'estimated']);
const IsoDate = z.string().regex(/^\d{4}-\d{2}-\d{2}/, 'ISO date');
const MonthDay = z.string().regex(/^\d{2}-\d{2}$/, 'MM-DD');
const Slug = z.string().min(1);

/** Sourced<T> | null. Missing keys are treated as null. */
export const sourced = (value) => z.object({
  value,
  source_id: Slug,
  as_of: IsoDate,
  confidence: Confidence,
  note: z.string().nullish(),
}).nullish().transform((v) => v ?? null);

const Envelope = { version: z.number().int(), generated_at: z.string() };

export const FACILITY_TYPES = ['ski_area', 'indoor', 'training_center'];
/** Missing until the build emits it; treated as a ski area. */
const FacilityType = z.enum(FACILITY_TYPES).nullish().transform((v) => v ?? 'ski_area');

export const CRITERIA = ['diehard', 'luxury', 'athlete_development', 'heritage', 'operator_compensation', 'year_round_training', 'owner_selection'];

export const TierACriterion = z.object({
  // A criterion added to the contract later still renders (humanized) instead of dropping the resort.
  criterion: z.string().min(1),
  rationale: z.string().nullish(),
  source_id: Slug,
});

const strList = z.array(z.string()).nullish().transform((v) => v ?? []);
const numOrNull = z.number().nullish().transform((v) => v ?? null);

// ── Career (Phase 4 contract) ──
// Defined in labels.js so the panel can use the order without loading Zod.
export { CERT_LEVELS };

export const PayRow = z.object({
  cert_level: z.enum(CERT_LEVELS),
  hourly_low: numOrNull,
  hourly_high: numOrNull,
  confidence: Confidence,
  source_id: Slug,
  as_of: IsoDate,
  season: z.string().nullish(),
  stale: z.boolean().nullish().transform((v) => Boolean(v)),
  aggregate_count: z.number().int().nullish().transform((v) => v ?? null),   // reported rows only
});

// The rent lucrativeness used (owner decision 2026-10-14): the median of the sourced median rents, else Zillow's
// typical rent (ZORI), else ACS, else HUD FMR. A bad block drops the rent line, never the resort.
export const RentUsed = z.object({
  value: z.number(),
  basis: z.string().min(1),
  label: z.string().min(1),
  source_ids: z.array(Slug).min(1),
  as_of: IsoDate,
  confidence: Confidence,
  note: z.string().nullish().transform((v) => v ?? null),
  unit: z.string().nullish().transform((v) => v ?? null),
  count: z.number().int().nullish().transform((v) => v ?? null),
  publishers: strList,
  period: z.object({ first: z.string(), last: z.string() }).nullish().transform((v) => v ?? null),
  geography: z.object({ level: z.string(), id: z.string().nullish(), name: z.string() }).nullish().transform((v) => v ?? null),
  stale: z.boolean().nullish().transform((v) => Boolean(v)),
}).nullish().catch(null).transform((v) => v ?? null);

export const Career = z.object({
  pay: z.array(PayRow).nullish().transform((v) => v ?? []),
  private_rate: sourced(z.object({ low: numOrNull, high: numOrNull, unit: z.enum(['hour', 'half_day', 'full_day']) })),
  private_split: sourced(z.number().min(0).max(100)),
  lucrativeness: z.object({
    low: numOrNull,
    mid: numOrNull,
    high: numOrNull,
    status: z.string(),
    assumptions: z.array(z.object({
      key: z.string(),
      value: z.union([z.number(), z.string(), z.boolean()]).nullish(),
      label: z.string(),
    })).nullish().transform((v) => v ?? []),
    rent: RentUsed,
  }).nullish().transform((v) => v ?? null),
  stale_fields: strList,
});

// Owner decision 6: a researched access rating per Tier A resort. A bad value drops the rating, never the resort.
export const ACCESS_RATINGS = ['convenient', 'transit_friendly', 'mixed', 'car_centric'];
export const Access = z.object({
  rating: z.enum(ACCESS_RATINGS),
  summary_md: z.string().nullish().transform((v) => v ?? null),
  source_id: Slug,
  as_of: IsoDate,
  confidence: Confidence,
}).nullish().catch(null).transform((v) => v ?? null);

// The map file shown in the trail map dialog (image_*): a bad value drops the file only and keeps the link.
const orNull = (t) => t.nullish().catch(null).transform((v) => v ?? null);
export const OfficialTrailmap = z.object({
  url: z.string().regex(/^https:\/\//, 'https link'),
  format: z.enum(['pdf', 'jpg', 'png', 'page']),
  season: z.string().nullish().transform((v) => v ?? null),
  source_id: Slug,
  as_of: IsoDate,
  confidence: Confidence,
  note: z.string().nullish(),
  image_url: orNull(z.string().regex(/^https:\/\//, 'https link')),
  image_format: orNull(z.enum(['jpg', 'png', 'webp', 'pdf'])),
  image_source_id: orNull(Slug),
  image_as_of: orNull(IsoDate),
  image_confidence: orNull(Confidence),
  image_note: orNull(z.string()),
}).transform((v) => (v.image_url && v.image_format ? v : { ...v, image_url: null, image_format: null }))
  .nullish().catch(null).transform((v) => v ?? null);

// ── Live cams and jobs (links only; ARCHITECTURE "Webcams and jobs"). A bad item drops only that item. ──
const HttpsUrl = z.string().regex(/^https:\/\//, 'https link');
const YearMonth = z.string().regex(/^20\d\d-(0[1-9]|1[0-2])$/, 'YYYY-MM');
// Transit agency sites from GTFS agency.txt; many are still plain http. A bad link becomes null.
const HttpUrl = z.string().regex(/^https?:\/\//, 'web link').nullish().catch(null).transform((v) => v ?? null);
const Cited = { source_id: Slug, as_of: IsoDate, confidence: Confidence, note: z.string().nullish() };
const keepValid = (item) => z.array(item.nullable().catch(null)).nullish().transform((a) => (a ?? []).filter(Boolean));

export const WEBCAM_KINDS = ['page', 'image', 'stream'];
export const Webcams = z.object({
  cams_page: z.object({ url: HttpsUrl, ...Cited }).nullish().catch(null).transform((v) => v ?? null),
  cams: keepValid(z.object({ label: z.string().min(1), url: HttpsUrl, kind: z.enum(WEBCAM_KINDS), ...Cited })),
}).nullish().catch(null).transform((v) => (v && (v.cams_page || v.cams.length) ? v : null));

export const ROLE_GROUPS = ['ski_school', 'coaching', 'management', 'corporate', 'all'];
export const JobLink = z.object({
  employer_id: Slug,
  role_group: z.enum(ROLE_GROUPS),
  disciplines: strList,
  label: z.string().min(1),
  url: HttpsUrl,
  ...Cited,
});
export const Jobs = z.object({
  links: keepValid(JobLink),
  feed: z.boolean().nullish().transform((v) => Boolean(v)),
  // The source's own words on when hiring or training happens; a bad value drops only the window. start_month and
  // end_month (YYYY-MM) are what pipeline/hiring.py reads from the text, null when it is not explicit.
  hiring_window: z.object({
    text: z.string().min(1), ...Cited,
    start_month: YearMonth.nullish().catch(null).transform((v) => v ?? null),
    end_month: YearMonth.nullish().catch(null).transform((v) => v ?? null),
  }).nullish().catch(null).transform((v) => v ?? null),
}).nullish().catch(null).transform((v) => (v && (v.links.length || v.hiring_window) ? v : null));

// ── Pass membership (ARCHITECTURE "Pass membership"). A bad membership drops only that membership. ──
export const PASS_IDS = ['epic', 'ikon', 'mountain_collective', 'indy'];
export const PassMembership = z.object({
  pass: z.enum(PASS_IDS),
  access: z.enum(['unlimited', 'limited', 'unspecified']),
  days: z.number().int().positive().nullish().transform((v) => v ?? null),
  blackout: z.boolean().nullish().transform((v) => v ?? null),
  season: z.string().regex(/^20\d\d\/\d\d$/, 'season'),
  season_fallback: z.boolean().nullish().transform((v) => Boolean(v)),
  ...Cited,
});

/** data/build/jobs/postings.json (pipeline/jobs_feed.py, daily). */
export const PostingsFile = z.object({
  ...Envelope,
  fetched_at: z.string().nullish(),
  boards: keepValid(z.object({
    employer_id: Slug, employer_name: z.string().min(1), vendor: z.string(), board: z.string(), url: HttpsUrl,
    source_id: Slug, status: z.string(), fetched_at: z.string().nullish(), as_of: IsoDate.nullish(),
    total: z.number().int().nullish(), matched: z.number().int().nullish(),
  })),
  postings: keepValid(z.object({
    id: z.string().min(1), employer_id: Slug, title: z.string().min(1), location: z.string().nullish(),
    department: z.string().nullish(), url: HttpsUrl, role_group: z.string(), resort_ids: z.array(z.string()),
    source_id: Slug, as_of: IsoDate, confidence: Confidence, fetched_at: z.string(),
  })),
});

// ── Housing search links (ARCHITECTURE "Housing search"; links only). A bad tool drops only that tool. ──
export const TOOL_KINDS = ['employer_portal', 'housing_authority', 'listing_site', 'facebook_group', 'craigslist',
  'property_manager', 'app', 'other'];
export const HousingSearch = z.object({
  furnished_finder: z.object({ town: z.string().min(1), url: HttpsUrl, ...Cited }).nullish().catch(null).transform((v) => v ?? null),
  tools: keepValid(z.object({
    name: z.string().min(1),
    kind: z.string().min(1),   // a kind added to the contract later renders humanized
    url: HttpsUrl,
    why: z.string().min(1),
    scope: z.enum(['resort', 'cluster']).nullish().transform((v) => v ?? null),
    named_by: z.number().int().positive(),
    source_ids: z.array(Slug).min(1),
    as_of: IsoDate,
    confidence: Confidence,
    note: z.string().nullish(),
  })),
}).nullish().catch(null).transform((v) => (v && (v.furnished_finder || v.tools.length) ? v : null));

// ── Events (ROADMAP item 22; ARCHITECTURE "Events"). A bad item drops only that item; a bad block only the block. ──
const WebUrl = z.string().regex(/^https?:\/\//, 'web link');
const opt = (t) => t.nullish().catch(null).transform((v) => v ?? null);
const SText = z.object({ value: z.string().min(1), ...Cited });
const SUrl = z.object({ value: WebUrl, ...Cited });
const SDate = z.object({ value: IsoDate, ...Cited });
const OrgName = z.object({ name: z.string().min(1), url: opt(WebUrl), ...Cited });
const Label = z.object({ id: z.string().min(1), label: z.string().min(1) });

/** Resort.events: the events a resort hosts (the panel's "Events here"). */
export const ResortEvents = z.object({
  count: z.number().int().positive(),
  items: keepValid(z.object({
    id: Slug, name: z.string().min(1), discipline_label: z.string().nullish(),
    start: opt(IsoDate), end: opt(IsoDate), season: opt(z.string()), published: z.boolean(),
    season_long: z.boolean().nullish().transform((v) => Boolean(v)), timing: opt(z.string()),
    source_id: opt(Slug), as_of: opt(IsoDate), confidence: opt(Confidence),
  })),
}).nullish().catch(null).transform((v) => (v && v.items.length ? v : null));

export const EventVenue = z.object({
  id: Slug, name: z.string().min(1), kind: z.string().min(1), state: opt(z.string().length(2)), country: opt(z.string().length(2)),
  town: opt(z.string()), resort_id: opt(Slug), mapped: z.boolean(),
  location: z.object({
    lat: z.number().min(-90).max(90), lon: z.number().min(-180).max(180), precision: z.enum(['venue', 'town', 'region']),
    source_id: Slug, as_of: opt(IsoDate), confidence: opt(Confidence), note: z.string().nullish(),
  }),
});

export const EventRecord = z.object({
  id: Slug, name: z.string().min(1), discipline: z.string().min(1), disciplines_also: strList, group: z.string().min(1),
  levels: strList, venue_id: Slug,   // [] when no source says who can enter
  series: opt(z.object({ id: Slug, name: z.string().min(1) })),
  organizer: opt(OrgName), sanctioning: opt(OrgName), format: opt(SText),
  edition_2026_27: opt(z.object({ start: IsoDate, end: opt(IsoDate), ...Cited })),
  last_edition: opt(z.object({ season: z.string(), start: opt(IsoDate), end: opt(IsoDate), ...Cited })),
  usual_timing: opt(SText), season_long: opt(z.object({ value: z.literal(true), ...Cited })),
  signup: opt(z.object({
    method: opt(z.string()), url: opt(SUrl), platform: opt(SText), opens: opt(SDate), deadline: opt(SDate),
    fee_usd: opt(z.object({ value: z.number().nonnegative(), ...Cited })), requirements: opt(SText),
  })),
  website: opt(SUrl), results_url: opt(SUrl), calendar_url: opt(SUrl),
  months: z.array(z.number().int().min(1).max(12)).nullish().transform((v) => v ?? []),
  program: z.boolean().nullish().transform((v) => Boolean(v)),
});

/** data/build/events.json (pipeline/events.py), loaded only in EVENTS mode. */
export const EventsFile = z.object({
  ...Envelope,
  season: z.object({ label: z.string(), start: IsoDate, end: IsoDate }),
  groups: z.array(Label.extend({ color: z.string().regex(/^#[0-9a-fA-F]{6}$/), disciplines: z.array(Label) })).min(1),
  levels: z.array(Label).min(1),
  signup_methods: z.array(Label),
  venue_kinds: z.array(Label),
  month_chips: z.array(z.number().int().min(1).max(12)).min(1),
  venues: keepValid(EventVenue),
  events: keepValid(EventRecord),
  calendars: keepValid(z.object({ id: Slug, name: z.string().min(1), discipline: z.string(), group: z.string(), region: z.string(), url: SUrl })),
});

// ── Snowkite layer (docs/map/SNOWKITE.md; pipeline/snowkite.py), loaded on the first use of its Layers box ──
// A bad zone or event drops only itself; a bad block only the block. A zone with no location lists but draws no marker.
const SkLat = z.number().min(-90).max(90);
const SKZone = z.object({
  id: z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/), name: z.string().min(1), kind: z.string().min(1), state: z.string().length(2),
  surface: strList,
  location: opt(z.object({ lat: SkLat, lon: z.number().min(-180).max(180), precision: z.enum(['spot', 'area', 'region']), ...Cited })),
  elevation_ft: opt(z.object({ value: z.number(), ...Cited })),
  months: opt(z.object({ value: z.array(z.number().int().min(1).max(12)).min(1), ...Cited })),
  wind: opt(SText), snow_ice: opt(SText), terrain: opt(SText),
  hazards: keepValid(SText),
  access: opt(z.object({ road: opt(z.string()), parking: opt(z.string()), fees: opt(z.string()), permit: opt(z.string()), ...Cited })),
  website: opt(SUrl),
  events: strList,
  ideal_zone_ids: strList,   // computed ideal zones at this zone (docs/map/SNOWKITE.md "Ideal zones"), ids only
  report: opt(z.object({ summary: z.string().min(1), source_ids: z.array(Slug).min(1) })),
  // Zone outlines (docs/map/SNOWKITE.md "Zone outlines"): rings of [lon, lat], traced from land cover and elevation data.
  outline: opt(z.object({
    method: z.enum(['lake', 'open_patch']),
    rings: z.array(z.array(z.tuple([z.number().min(-180).max(180), SkLat])).min(4)).min(1),
    acres: z.number().positive(), source_ids: z.array(Slug).min(1), as_of: IsoDate, confidence: Confidence, note: z.string().nullish(),
  })),
});
// A YouTube video with its resolved point (the map links to it; nothing loads from YouTube).
const SKVideo = z.object({
  id: z.string().regex(/^yt-[A-Za-z0-9_-]{11}$/),
  url: z.string().regex(/^https:\/\/(www\.)?youtube\.com\/watch\?v=[A-Za-z0-9_-]{11}$/),
  title: z.string().min(1), place: z.string().min(1), state: z.string().length(2),
  zone_id: opt(Slug), year: opt(z.number().int()),
  point_from: z.enum(['video', 'zone', 'none']),
  point: opt(z.object({ lat: SkLat, lon: z.number().min(-180).max(180), precision: z.enum(['spot', 'area', 'region']),
    source_id: opt(Slug), as_of: opt(IsoDate), confidence: opt(Confidence) })),
  accessed_date: IsoDate, confidence: Confidence, note: z.string().nullish(),
});
const SKEvent = z.object({
  id: Slug, name: z.string().min(1), discipline: z.string(),
  venue: z.object({
    id: Slug, name: z.string().min(1), state: opt(z.string()), town: opt(z.string()),
    location: z.object({ lat: SkLat, lon: z.number().min(-180).max(180), precision: z.enum(['venue', 'town', 'region']), source_id: Slug, as_of: opt(IsoDate), confidence: opt(Confidence) }),
  }),
  series: opt(z.object({ id: Slug, name: z.string().min(1) })), organizer: opt(OrgName), format: opt(SText),
  edition_2026_27: opt(z.object({ start: IsoDate, end: opt(IsoDate), ...Cited })),
  last_edition: opt(z.object({ season: z.string(), start: opt(IsoDate), end: opt(IsoDate), ...Cited })),
  usual_timing: opt(SText), season_long: opt(z.object({ value: z.literal(true), ...Cited })),
  signup: opt(z.object({ method: opt(z.string()), url: opt(SUrl), opens: opt(SDate), deadline: opt(SDate) })),
  website: opt(SUrl),
  months: z.array(z.number().int().min(1).max(12)).nullish().transform((v) => v ?? []),
  program: z.boolean().nullish().transform((v) => Boolean(v)),
});
// ── Ideal snowkite zones (docs/map/SNOWKITE.md "Ideal zones"; pipeline/snowkite_ideal.py) ── computed estimates. The
// `ideal` block of snowkite.json names the lists, marks and files; snowkite_ideal.json loads when a list is turned on.
const HexColor = z.string().regex(/^#[0-9a-fA-F]{6}$/);
const Compass = z.enum(['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']);
const SKIdealList = z.object({ id: z.string().min(1), label: z.string().min(1), color: HexColor, shape: z.enum(['ring', 'square', 'triangle']),
  counts: z.record(z.string(), z.number().int()).nullish().transform((v) => v ?? {}), ranked: opt(z.number().int()) });
const SKIdealMark = z.object({ size_px: z.number().positive(), stroke_px: z.number().positive(), second_tier_scale: z.number().positive() });
const SKIdealFiles = z.record(z.string(), z.string().regex(/^[a-z0-9_]+\.json$/));
const SKIdealHead = z.object({ as_of: IsoDate, confidence: Confidence, files: SKIdealFiles, tiers: z.array(Label).min(1), lists: z.array(SKIdealList).min(1), mark: SKIdealMark });
const KiteCell = z.union([z.tuple([z.number(), z.number()]), z.string(), z.null()]);
const KiteRow = z.union([z.string(), z.array(KiteCell)]).nullish().transform((v) => v ?? null);
const SKIdealZone = z.object({
  id: z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/), name: z.string().min(1), state: z.string().length(2),
  lat: SkLat, lon: z.number().min(-180).max(180),
  lists: z.record(z.string(), z.object({ score: z.number(), rank: z.number().int().positive(), tier: opt(z.string()) })),
  score: z.object({ wind: z.number(), surface: z.number(), terrain: z.number(), access: z.number(), season: z.number(), face: opt(z.number()) }),
  acres: z.number().positive(), expanse_acres: opt(z.number().positive()), size: opt(z.string()),
  surface: z.string(), band: z.string(), classes: strList, elev_m: z.tuple([z.number(), z.number(), z.number()]),
  face: opt(z.object({ aspect: Compass, relief_m: z.number(), slope_deg: z.number(), upslope_share: z.number() })),
  season: z.array(z.number().int().min(1).max(12)), prevailing: opt(Compass), wind_basis: z.string(),
  station: opt(z.object({ name: z.string().min(1), km: z.number(), stations: opt(z.number().int()) })),
  wind: z.object({ usable: z.array(z.number().nullable()), from: opt(z.array(Compass.nullable())) }),
  kite: KiteRow, kite_face: KiteRow,
  access: z.object({ road_km: z.number(), airport: opt(z.string()), airport_km: opt(z.number()) }),
  land_note: opt(z.object({ unit: z.string().min(1), relation: z.enum(['inside', 'near']), km: z.number() })),
  established_zone_id: opt(z.string()),
  outline: z.array(z.tuple([z.number().min(-180).max(180), SkLat])).min(3),
});
export const SnowkiteIdealFile = z.object({
  ...Envelope,
  as_of: IsoDate, confidence: Confidence, source_ids: z.array(Slug).min(1),
  tier: opt(z.string()), files: SKIdealFiles,
  months: z.array(z.number().int().min(1).max(12)).min(1),
  weights: z.object({ wind: z.number(), surface: z.number(), terrain: z.number(), access: z.number(), season: z.number() }),
  rider_kg: z.number().positive(),
  tiers: z.array(Label).min(1), lists: z.array(SKIdealList).min(1),
  labels: z.record(z.string(), z.record(z.string(), z.string())),
  mark: SKIdealMark,
  zones: keepValid(SKIdealZone),
});
export const SnowkiteFile = z.object({
  ...Envelope,
  ideal: opt(SKIdealHead),
  kinds: z.array(Label), surfaces: z.array(Label.extend({ color: z.string().regex(/^#[0-9a-fA-F]{6}$/) })),
  month_order: z.array(z.number().int().min(1).max(12)).length(12),
  season: opt(z.string()),
  states: z.record(z.string(), z.string()).nullish().transform((v) => v ?? {}),
  zones: keepValid(SKZone),
  events: keepValid(SKEvent),
  video: opt(z.object({ color: z.string().regex(/^#[0-9a-fA-F]{6}$/), label: z.string().min(1) })),
  videos: keepValid(SKVideo),
  summaries_waiting: z.number().int().nullish().transform((v) => v ?? 0),
});

// ── Freestyle layer (docs/map/FREESTYLE.md; pipeline/freestyle.py), loaded when the Freestyle layer is turned on ──
// A bad park, venue, club or event drops only that record; a bad block only the block.
const FsId = z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/);
const FsIds = z.array(z.string()).nullish().transform((v) => v ?? []);
const FsCount = z.number().nonnegative().nullish().transform((v) => v ?? null);
const FsPark = z.object({
  id: FsId, name: z.string().min(1),
  theme: opt(SText), difficulty: opt(z.object({ value: z.array(z.string()).min(1), ...Cited })),
  size: opt(z.object({ features: FsCount, acres: FsCount, length_ft: FsCount, jumps: FsCount, rails: FsCount, ...Cited })),
  halfpipe: opt(SText),
  uphill: opt(z.object({ method: z.string().nullish(), name: z.string().nullish(), lap_note: z.string().nullish(), ...Cited })),
  jump_shape: opt(SText), feature_style: opt(z.object({ value: z.array(z.string()).min(1), ...Cited })),
  limits: opt(SText), insurance: opt(SText), park_pass: opt(SText), builder: opt(OrgName),
  night: opt(z.object({ value: z.boolean(), ...Cited })), website: opt(SUrl),
  overview: opt(z.object({ summary: z.string().min(1), source_ids: z.array(Slug).min(1) })),
});
const FsPoint = z.object({ lat: SkLat, lon: z.number().min(-180).max(180), precision: z.enum(['venue', 'town']), from: z.string().nullish() });
const FsLocation = z.object({ lat: SkLat, lon: z.number().min(-180).max(180), precision: z.enum(['venue', 'town']), ...Cited });
const FsResort = z.object({
  id: FsId, name: z.string().min(1), state: z.string().length(2), lat: SkLat, lon: z.number().min(-180).max(180),
  park_count: z.number().int().positive().nullish().transform((v) => v ?? null),
  parks: keepValid(FsPark), summary: keepValid(FsPark), events: FsIds, clubs: FsIds,
  offsnow: keepValid(z.object({ id: FsId, km: z.number().nonnegative().nullish().transform((v) => v ?? null), tied: z.boolean().nullish().transform((v) => Boolean(v)) })),
});
const FsVenue = z.object({
  id: FsId, name: z.string().min(1), kind: z.array(z.string()).min(1), state: z.string().length(2), town: z.string().nullish(),
  resort_id: z.string().nullish(), point: FsPoint, location: opt(FsLocation), programs: opt(SText), notes: keepValid(SText),
  website: opt(SUrl), serves_resorts: FsIds,
});
const FsClub = z.object({
  id: FsId, name: z.string().min(1), kind: z.string().min(1), disciplines: FsIds, resort_ids: FsIds,
  state: z.string().length(2).nullish(), town: z.string().nullish(), point: opt(FsPoint), location: opt(FsLocation),
  ages: opt(SText), sanctioning: opt(SText), notes: keepValid(SText), website: opt(SUrl),
});
const FsEvent = z.object({
  id: Slug, name: z.string().min(1), discipline: z.string(), disciplines_also: FsIds, resort_id: FsId,
  series: opt(z.object({ id: Slug, name: z.string().min(1) })), organizer: opt(OrgName), format: opt(SText),
  edition_2026_27: opt(z.object({ start: IsoDate, end: opt(IsoDate), ...Cited })),
  last_edition: opt(z.object({ season: z.string(), start: opt(IsoDate), end: opt(IsoDate), ...Cited })),
  usual_timing: opt(SText), season_long: opt(z.object({ value: z.literal(true), ...Cited })),
  signup: opt(z.object({ method: opt(z.string()), url: opt(SUrl), opens: opt(SDate), deadline: opt(SDate) })),
  website: opt(SUrl),
  program: z.boolean().nullish().transform((v) => Boolean(v)),
});
const FsHex = z.string().regex(/^#[0-9a-fA-F]{6}$/);
export const FreestyleFile = z.object({
  ...Envelope,
  difficulties: z.array(Label.extend({ short: z.string().min(1) })), uphill_methods: z.array(Label),
  quick_uphill: z.string().nullish(), feature_styles: z.array(Label), venue_kinds: z.array(Label), club_kinds: z.array(Label),
  club_disciplines: z.array(Label), event_disciplines: z.array(Label),
  colors: z.object({ park: FsHex, offsnow: FsHex, club: FsHex }),
  offsnow_km: z.number().positive().nullish(),
  season: opt(z.string()),
  states: z.record(z.string(), z.string()).nullish().transform((v) => v ?? {}),
  resorts: keepValid(FsResort), events: keepValid(FsEvent), venues: keepValid(FsVenue), clubs: keepValid(FsClub),
  overviews_waiting: z.number().int().nullish().transform((v) => v ?? 0),
});

// ── Jet stream layer (docs/map/JETSTREAM.md; pipeline/jetstream.py), loaded on the first use of its Layers box ──
const Cite3 = { source_id: Slug, as_of: IsoDate, confidence: Confidence };
const Lon = z.number().min(-200).max(200);
const Lat = z.number().min(-90).max(90);
/** One branch of a path: axis points [lon, lat, speed_ms] and band points [lon, lat_south, lat_north], west to east. */
export const JetBranch = z.object({
  id: Slug,
  label: z.string().min(1),
  fastest: z.boolean().nullish().transform((v) => Boolean(v)),
  axis: z.array(z.tuple([Lon, Lat, z.number().nullable()]).nullable().catch(null)).transform((a) => a.filter(Boolean)),
  band: z.array(z.tuple([Lon, Lat.nullable(), Lat.nullable()]).nullable().catch(null)).nullish()
    .transform((a) => (a ?? []).filter(Boolean)),
}).refine((b) => b.axis.length >= 2, 'an axis needs two points');
export const JetLayer = z.object({
  // Layer ids join the address bar (?jet=), so they keep to lowercase words joined by underscores.
  id: z.string().regex(/^[a-z0-9]+(?:_[a-z0-9]+)*$/),
  label: z.string().min(1),
  kind: z.string().nullish(),
  phase: z.string().nullish(),
  strength: z.string().nullish(),
  strengths: z.array(z.string()).nullish().transform((v) => v ?? []),
  color: z.string().regex(/^#[0-9a-fA-F]{6}$/),
  seasons: z.array(z.string()),
  // The baseline's winters run in a row ("2016/17 to 2025/26"); the ENSO layers list theirs.
  season_range: z.string().nullish().transform((v) => v ?? null),
  branches: keepValid(JetBranch),
  overflies: z.object({
    states: keepValid(z.object({ code: z.string().min(2), name: z.string().min(1), branches: strList })),
    resorts: keepValid(z.object({ id: Slug, state: z.string().nullish(), branch: z.string().nullish() })),
  }),
  ...Cite3,
}).refine((l) => l.branches.length > 0, 'a layer needs a branch');
export const JetStreamFile = z.object({
  ...Envelope,
  season_label: z.string().min(1),
  level_hpa: z.number().positive(),
  sources: z.object({ winds: z.object(Cite3), enso: z.object(Cite3) }),
  layers: keepValid(JetLayer),
  // The latest RONI reading and the layer that matches it; a bad block drops the line, never the file.
  current: z.object({
    months: z.string().min(1),
    value: z.number(),
    phase: z.string().min(1),
    strength: z.string().nullish().transform((v) => v ?? null),
    layer: z.string().nullish().transform((v) => v ?? null),
    preliminary: z.boolean().nullish().transform((v) => Boolean(v)),
    ...Cite3,
  }).nullish().catch(null).transform((v) => v ?? null),
  method: z.string().nullish().transform((v) => v ?? null),
});

export const Resort = z.object({
  id: Slug,
  name: z.string().min(1),
  tier: z.enum(['A', 'B']),
  tier_a_criteria: z.array(TierACriterion).nullish().transform((v) => v ?? []),
  tier_a_status: z.enum(['draft', 'approved']).nullish().transform((v) => v ?? null),
  approval: z.object({ by: z.string().nullish(), date: z.string().nullish(), note: z.string().nullish() })
    .nullish().transform((v) => v ?? null),
  facility_type: FacilityType,
  owner: sourced(z.string()),
  lat: z.number().min(-90).max(90),
  lon: z.number().min(-180).max(180),
  location_source_id: z.string().nullish(),
  cluster_id: Slug,
  state: z.string().length(2).transform((s) => s.toUpperCase()),
  size: z.object({
    acres: sourced(z.number()),
    vertical_ft: sourced(z.number()),
    lifts: sourced(z.number()),
    ski_school_staff_est: sourced(z.number()),
  }),
  elevation: z.object({
    base_ft: sourced(z.number()),
    summit_ft: sourced(z.number()),
  }).nullish().transform((v) => v ?? { base_ft: null, summit_ft: null }),
  season: z.object({
    open_typical: sourced(MonthDay),
    close_typical: sourced(MonthDay),
    length_days: sourced(z.number()),
    training_start: sourced(MonthDay),
  }),
  terrain: z.object({
    beginner_pct: sourced(z.number()),
    intermediate_pct: sourced(z.number()),
    advanced_pct: sourced(z.number()),
    expert_pct: sourced(z.number()),
    character_tags: strList,
  }),
  fit: z.object({ enthusiast_types: strList, professional_types: strList })
    .nullish().transform((v) => v ?? { enthusiast_types: [], professional_types: [] }),
  clients: z.object({ profile_tags: strList, notes_md: z.string().nullish() })
    .nullish().transform((v) => v ?? { profile_tags: [], notes_md: null }),
  career: Career.nullish().transform((v) => v ?? null),
  // Phase 6: only reviewed editorial reaches the build; anything else is ignored.
  editorial: z.object({
    overview_md: z.string().nullish(),
    culture_md: z.string().nullish(),
    alexandre_take_md: z.string().nullish(),
    status: z.string(),
    source_ids: strList,
    reviewed_date: z.string().nullish(),
  }).nullish().transform((v) => (v && v.status === 'reviewed' ? v : null)),
  climate_available: z.boolean(),
  detail_available: z.boolean().nullish().transform((v) => Boolean(v)),
  trailmap_available: z.boolean().nullish().transform((v) => Boolean(v)),
  access: Access,
  // Link to the resort's own official trail map (never rehosted or embedded). A bad value drops the link only.
  official_trailmap: OfficialTrailmap,
  // Live cams and jobs links (never embedded); a bad value drops only that block.
  webcams: Webcams,
  jobs: Jobs,
  passes: keepValid(PassMembership),
  housing_search: HousingSearch,
  events: ResortEvents,
  // The resort has terrain park records in the Freestyle layer; parks is null when the sources name no park.
  freestyle: z.object({ parks: z.number().int().positive().nullish().transform((v) => v ?? null) }).nullish().catch(null).transform((v) => v ?? null),
  housing_summary: z.object({
    site_count: z.number().int().nonnegative().nullish(),
    cheapest_rent_monthly_low: numOrNull,
    cheapest_site_id: z.string().nullish(),
    has_transit: z.boolean().nullish(),
  }).nullish().transform((v) => v ?? null),
  sources: z.array(z.string()),
});

export const ResortsFile = z.object({ ...Envelope, resorts: z.array(z.unknown()) });

const Position = z.tuple([z.number(), z.number()]).rest(z.number());
const Ring = z.array(Position).min(4);
const PolygonGeom = z.object({ type: z.literal('Polygon'), coordinates: z.array(Ring) });
const MultiPolygonGeom = z.object({ type: z.literal('MultiPolygon'), coordinates: z.array(z.array(Ring)) });
const AreaGeom = z.union([PolygonGeom, MultiPolygonGeom]);

/** Envelope only; each feature is validated on its own so one bad record cannot blank the map. */
export const FeatureCollectionShell = z.object({
  type: z.literal('FeatureCollection'),
  features: z.array(z.unknown()),
}).passthrough();

export const ClusterFeature = z.object({
  type: z.literal('Feature'),
  geometry: AreaGeom,
  properties: z.object({
    id: Slug,
    name: z.string().min(1),
    states: z.array(z.string().length(2)).min(1).transform((a) => a.map((s) => s.toUpperCase())),
    resort_ids: z.array(z.string()),
    tier_a_count: z.number().int().nonnegative(),
    overview_md: z.string().nullish(),
    alexandre_take_md: z.string().nullish(),
    sources: z.array(z.string()).nullish().transform((v) => v ?? []),
  }),
});

export const ResortFeature = z.object({
  type: z.literal('Feature'),
  geometry: z.object({ type: z.literal('Point'), coordinates: Position }),
  properties: z.object({
    id: Slug,
    name: z.string(),
    tier: z.enum(['A', 'B']),
    facility_type: z.enum(FACILITY_TYPES).nullish(),
    cluster_id: z.string(),
    state: z.string(),
    acres: z.number().nullish(),
    vertical_ft: z.number().nullish(),
    lifts: z.number().nullish(),
    size_rank: z.number().int().min(1).max(5).nullish().transform((v) => v ?? 1),
    // Recolor values (Phase 4); absent until the build emits them.
    season_length_days: numOrNull,
    snowfall_annual_in: numOrNull,
    lucrativeness_mid: numOrNull,
  }),
});

export const StateFeature = z.object({
  type: z.literal('Feature'),
  geometry: AreaGeom,
  properties: z.object({ code: z.string().length(2), name: z.string() }),
});

export const StatesFile = z.object({
  ...Envelope,
  states: z.array(z.object({
    code: z.string().length(2).transform((s) => s.toUpperCase()),
    name: z.string().min(1),
    cluster_ids: z.array(z.string()),
    resort_count: z.number().int().nonnegative(),
  })),
});

export const SourcesFile = z.object({
  ...Envelope,
  sources: z.array(z.object({
    id: Slug,
    url: z.string(),
    title: z.string(),
    accessed_date: z.string().nullish(),
    note: z.string().nullish(),
  })),
});

const num = z.number().nullish().transform((v) => v ?? null);

export const ClimateMonth = z.object({
  resort_id: z.string(),
  month: z.number().int().min(1).max(12),
  snowfall_in: num,
  powder_days: num,
  banner_days: num,
  avg_storm_depth_in: num,
  density_pct_median: num,
  density_mix: z.object({ dry: z.number(), average: z.number(), moist: z.number() })
    .nullish().transform((v) => v ?? null),
  density_source: z.enum(['snotel', 'estimated']).nullish().transform((v) => v ?? null),
  temp_high_f: num,
  temp_low_f: num,
  wind_mph: num,
  sun_pct: num,
});

export const ClimateFile = z.object({
  ...Envelope,
  resort_id: z.string(),
  source_ids: z.array(z.string()),
  period: z.object({ start_year: z.number().int(), end_year: z.number().int() }),
  months: z.array(ClimateMonth).min(1).max(12),
});

// Heat map settings (definitions.json `heat`, from config/definitions.yaml).
const Hex = z.string().regex(/^#[0-9a-fA-F]{6}$/);
const HeatBox = z.object({ west: z.number(), south: z.number(), east: z.number(), north: z.number() });
// Classed modes: `breaks` split the values into breaks.length + 1 classes, one color each.
const HeatMode = z.object({
  scale: z.enum(['linear', 'sqrt', 'classed']).default('linear'),
  domain: z.tuple([z.number(), z.number()]).nullish(),
  domain_min: z.number().nullish(),
  ticks: z.array(z.number()).nullish(),
  breaks: z.array(z.number()).nullish(),
  colors: z.array(Hex).nullish(),
  legend_compress_below: z.number().nullish(),
  legend_ticks: z.array(z.number()).nullish(),
}).passthrough().refine((m) => m.scale !== 'classed' || (m.breaks && m.colors && m.colors.length === m.breaks.length + 1),
  { message: 'a classed mode needs breaks and one more color than breaks' });
export const HeatDefinitions = z.object({
  ramp: z.object({ name: z.string(), colors: z.array(Hex).min(2) }).passthrough(),
  regions: z.object({ lower48: HeatBox, alaska: HeatBox }).passthrough(),
  field: z.object({
    neighbors: z.number().int().positive(),
    min_distance_km: z.number().positive(),
    decluster_km: z.number().nonnegative(),
    full_opacity_km: z.number().positive(),
    fade_end_km: z.number().positive(),
    max_alpha: z.number().positive().max(1),
    floor_alpha: z.number().positive().max(1),
    px_per_degree: z.number().positive(),
    grid_step_px: z.number().int().positive(),
    max_pixels: z.number().int().positive(),
  }).passthrough(),
  modes: z.object({ lucrativeness: HeatMode, season: HeatMode, snowfall: HeatMode }).passthrough(),
  neutral: Hex.nullish(),
  // Season length fade (pipeline rasters and the browser fallback); null keeps `field`.
  season: z.object({
    full_opacity_km: z.number().positive(),
    fade_end_km: z.number().positive(),
    floor_alpha: z.number().min(0).max(1),
    fade_to: z.enum(['neutral', 'alpha']).default('neutral'),
    no_data_reach_km: z.number().nonnegative(),
  }).passthrough().nullish(),
}).passthrough();

/** heat/<mode>.json: precomputed heat rasters (pipeline/heat.py). */
const Corner = z.tuple([z.number(), z.number()]);
export const HeatRasterFile = z.object({
  version: z.number().int(),
  generated_at: z.string(),
  mode: z.string(),
  units: z.string(),
  scale: z.enum(['linear', 'sqrt', 'classed']),
  domain: z.object({ min: z.number(), max: z.number() }),
  ticks: z.array(z.number()).min(2),
  ramp: z.array(Hex).min(2).nullish(),            // linear and sqrt
  breaks: z.array(z.number()).min(1).nullish(),   // classed
  colors: z.array(Hex).min(2).nullish(),          // classed, one more than breaks
  legend: z.object({ ticks: z.array(z.number()).min(1), compress_below: z.number().nullish() }).passthrough().nullish(),
  // Snowfall: NOAA station normals and NRCS SNOTEL mountain stations, shaped by the terrain, with resort pockets.
  // Season length: resort values only.
  background: z.object({ source_id: z.string(), as_of: z.string(), confidence: Confidence, stations: z.number().int().nonnegative() }).passthrough().nullish(),
  mountain_stations: z.object({ source_id: z.string(), as_of: z.string(), confidence: Confidence, stations: z.number().int().nonnegative() }).passthrough().nullish(),
  terrain: z.object({ source_id: z.string(), as_of: z.string() }).passthrough().nullish(),
  pockets: z.object({ resorts: z.number().int().nonnegative(), radius_km: z.number().positive() }).passthrough().nullish(),
  attribution: z.string().min(1).nullish(),
  isolines: z.object({
    levels: z.array(z.number()),
    major_step: z.number().positive(),
    files: z.array(z.object({ region: z.enum(['lower48', 'alaska']), file: z.string().regex(/^[a-z0-9-]+\.geojson$/) }).passthrough()),
  }).passthrough().nullish(),
  rasters: z.array(z.object({
    region: z.enum(['lower48', 'alaska']),
    image: z.string().regex(/^[a-z0-9-]+\.png$/),
    width: z.number().int().positive(),
    height: z.number().int().positive(),
    coordinates: z.tuple([Corner, Corner, Corner, Corner]),
  }).passthrough()).min(1),
}).passthrough().refine((r) => (r.scale === 'classed'
  ? Boolean(r.breaks && r.colors && r.colors.length === r.breaks.length + 1)
  : Boolean(r.ramp)), { message: 'classed rasters need breaks and colors; other scales need a ramp' });

/** definitions.json: the keys the UI reads are checked; the rest passes through. */
export const DefinitionsFile = z.object({
  // A malformed heat block only turns the heat maps off; the rest of the file still counts.
  heat: HeatDefinitions.nullish().catch(null),
  snow: z.object({
    powder_day_in: z.number().positive().nullish(),
    banner_day_in: z.number().positive().nullish(),
  }).passthrough().nullish(),
  density: z.object({
    dry_max_pct: z.number().positive().nullish(),
    moist_min_pct: z.number().positive().nullish(),
  }).passthrough().nullish(),
  reports: z.object({ aggregation_min: z.number().int().positive().nullish() }).passthrough().nullish(),
  submissions: z.object({ endpoint: z.string().nullish() }).passthrough().nullish(),
}).passthrough();

// ── Resort detail (Phase 5): data/build/detail/<id>.json ──
const LineGeom = z.object({ type: z.literal('LineString'), coordinates: z.array(Position).min(2) });
const MultiLineGeom = z.object({ type: z.literal('MultiLineString'), coordinates: z.array(z.array(Position).min(2)).min(1) });
const AnyLine = z.union([LineGeom, MultiLineGeom]);

export const LiftFeature = z.object({
  type: z.literal('Feature'),
  geometry: AnyLine,
  properties: z.object({ name: z.string().nullish(), lift_type: z.string().nullish(), source_id: z.string().nullish() })
    .passthrough().nullish().transform((v) => v ?? {}),
});

export const Commute = z.object({
  mode: z.enum(['drive', 'bus', 'walk', 'shuttle']),
  minutes: numOrNull,
  distance_mi: numOrNull,
  transit_route_ids: strList,
  geometry: AnyLine.nullish().transform((v) => v ?? null),
  source_id: z.string().nullish(),
});

export const HousingSite = z.object({
  id: Slug,
  resort_id: z.string().nullish(),
  name: z.string().min(1),
  town: z.string().min(1).nullish().catch(null).transform((v) => v ?? null),   // sourced, or read from the listed address
  type: z.enum(['resort_owned', 'master_lease', 'unspecified', 'market']),
  lat: z.number().min(-90).max(90),
  lon: z.number().min(-180).max(180),
  location_source_id: z.string().nullish(),
  listing_source_id: z.string().nullish().transform((v) => v ?? null),   // the page that lists the site
  precision: z.enum(['building', 'neighborhood']),
  address: sourced(z.string()),   // required by the pipeline for building precision
  rent_monthly: sourced(z.object({ low: numOrNull, high: numOrNull })),
  occupancy: z.enum(['shared', 'private', 'mixed']).nullish().transform((v) => v ?? null),
  deposit: sourced(z.number()),
  eligibility_note: z.string().nullish(),
  confidence: Confidence.nullish(),
  verified_date: z.string().nullish(),
  commutes: z.array(Commute).nullish().transform((v) => v ?? []),
});

export const DetailFile = z.object({
  version: z.number().int(),
  generated_at: z.string(),
  resort_id: z.string(),
  base_area: z.object({ lat: z.number(), lon: z.number(), source_id: z.string().nullish() }).nullish().transform((v) => v ?? null),
  // Arrays are validated per item in data.js so one odd lift cannot hide the rest.
  lifts: z.object({ type: z.literal('FeatureCollection'), features: z.array(z.unknown()) }).passthrough()
    .nullish().transform((v) => v ?? { type: 'FeatureCollection', features: [] }),
  housing: z.array(z.unknown()).nullish().transform((v) => v ?? []),
  rent_reported: sourced(z.object({ low: numOrNull, high: numOrNull })),   // Phase 7 area aggregate
  rent_baseline: z.object({
    county_fips: z.string().nullish(),
    county_name: z.string().nullish(),
    fmr: z.object({ studio: sourced(z.number()), one_br: sourced(z.number()), two_br: sourced(z.number()) })
      .nullish().transform((v) => v ?? { studio: null, one_br: null, two_br: null }),
    acs_median_gross_rent: sourced(z.number()),
  }).nullish().transform((v) => v ?? null),
  transit: z.object({
    routes: z.array(z.object({
      id: z.string(), agency: z.string().nullish(), short_name: z.string().nullish(), long_name: z.string().nullish(),
      agency_name: z.string().nullish().transform((v) => v ?? null), agency_url: HttpUrl,
      color: z.string().nullish(), geometry: AnyLine,
    })).nullish().transform((v) => v ?? []),
    stops: z.array(z.object({ id: z.string(), name: z.string(), lat: z.number(), lon: z.number(), route_ids: strList }))
      .nullish().transform((v) => v ?? []),
    source_ids: strList,
    // One entry per GTFS feed: its validity and the schedule note flags (ARCHITECTURE.md, Phase 5).
    feeds: keepValid(z.object({
      source_id: z.string(), agency: z.string(), as_of: z.string(), valid_to: z.string().nullish().transform((v) => v ?? null),
      agencies: keepValid(z.object({ name: z.string(), url: HttpUrl })),
      covers_winter: z.boolean().nullish().transform((v) => v ?? null), ended: z.boolean().nullish().transform((v) => v ?? null),
    })),
  }).nullish().transform((v) => v ?? null),
  isochrones: z.array(z.object({
    minutes: z.number(), mode: z.string().nullish(), geometry: AreaGeom, source_id: z.string().nullish(),
  })).nullish().transform((v) => v ?? []),
  access: Access,
});

// ── Trail map (data/build/trailmap/<resort_id>.json, contract in docs/map/ARCHITECTURE.md) ──
export const DIFFICULTY_US = ['green', 'blue', 'black', 'double_black', 'terrain_park'];
const RunGeom = z.union([AnyLine, PolygonGeom, MultiPolygonGeom]);
export const RunFeature = z.object({
  type: z.literal('Feature'),
  geometry: RunGeom,
  properties: z.object({
    name: z.string().nullish().transform((v) => v ?? null),
    difficulty: z.string().nullish().transform((v) => v ?? null),
    // An unknown sign value draws as unrated rather than dropping the run.
    difficulty_us: z.string().nullish().transform((v) => (DIFFICULTY_US.includes(v) ? v : null)),
    grooming: z.string().nullish().transform((v) => v ?? null),
    lit: z.boolean().nullish().transform((v) => v ?? null),
  }).passthrough(),
});
export const TrailMapFile = z.object({
  version: z.number().int(),
  generated_at: z.string(),
  resort_id: z.string(),
  source_id: z.string(),
  // Features are validated one by one in data.js so one odd run cannot hide the rest.
  runs: z.object({ type: z.literal('FeatureCollection'), features: z.array(z.unknown()) }).passthrough(),
  lifts: z.object({ type: z.literal('FeatureCollection'), features: z.array(z.unknown()) }).passthrough()
    .nullish().transform((v) => v ?? { type: 'FeatureCollection', features: [] }),
  bounds: z.tuple([z.number(), z.number(), z.number(), z.number()])
    .refine(([w, s, e, n]) => w <= e && s <= n && w >= -180 && e <= 180 && s >= -90 && n <= 90, 'bounds [west, south, east, north]'),
});
