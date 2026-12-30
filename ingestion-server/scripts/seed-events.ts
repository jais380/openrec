/**
 * Seeds synthetic interaction events through POST /events so a recommendation engine has
 * something structured to train on. No dependencies beyond Node 20 (fetch, node:util).
 *
 *   npx tsx scripts/seed-events.ts --project <uuid> --events 20000
 *   npx tsx scripts/seed-events.ts --help
 */
import { setTimeout as sleep } from "node:timers/promises";
import { parseArgs } from "node:util";

// createInteractionEventBatchSchema allows 1 to 500 events per request
const MAX_EVENTS_PER_REQUEST = 500;
// interactionValue is validated as 1 to 5
const MIN_VALUE = 1;
const MAX_VALUE = 5;
const USER_ACTIVITY_SKEW = 0.7;
const MAX_ATTEMPTS = 5;
const RETRYABLE_STATUSES = new Set([408, 425, 429, 500, 502, 503, 504]);
const UUID_PATTERN =
  /^[\da-f]{8}-[\da-f]{4}-[1-8][\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/i;

interface FunnelStage {
  eventType: string;
  minValue: number;
  maxValue: number;
}

interface SeedEvent {
  projectId: string;
  userId: string;
  itemId: string;
  eventType: string;
  interactionValue: number;
}

interface SeedOptions {
  url: string;
  projects: string[];
  eventsPerProject: number;
  users: number;
  items: number;
  clusters: number;
  affinity: number;
  zipf: number;
  funnel: FunnelStage[];
  continueRates: number[];
  batchSize: number;
  concurrency: number;
  seed: number;
  userPrefix: string;
  itemPrefix: string;
  dryRun: boolean;
}

type Rng = () => number;

const USAGE = `
Seeds synthetic interaction events through POST {url}/events.

Required
  --project <uuid>        Project id. Repeat the flag for several projects (each gets its own users and items)

Size
  --events <n>            Events per project                      (default 20000)
  --users <n>             Users per project                       (default 1000)
  --items <n>             Items per project                       (default 500)

Shape of the data
  --clusters <n>          Taste groups of users and items         (default 8)
  --affinity <0-1>        Share of interactions inside a user's own taste groups (default 0.8)
  --zipf <n>              Item popularity skew, 0 = uniform       (default 1.0)
  --funnel <spec>         Stages in order as TYPE:minValue:maxValue, values 1-5
                          (default CLICK:1:2,PURCHASE:4:5)
  --continue <rates>      Chance of moving to the next stage: one number, or one per transition
                          (default 0.15). Liked items convert more often, other items less

Sending
  --url <base>            API base url                            (default $EVENTS_API_URL or http://localhost:3000)
  --batch-size <n>        Events per request, max ${MAX_EVENTS_PER_REQUEST}              (default 500)
  --concurrency <n>       Parallel requests                       (default 4)
  --seed <n>              Random seed, same seed = same data      (default 42)
  --user-prefix <text>    User id prefix                          (default user-)
  --item-prefix <text>    Item id prefix                          (default item-)
  --dry-run               Generate and summarise, send nothing
  --help

Environment
  API_TOKEN               Sent as "Authorization: Bearer <token>" when set

Example with more event types (use the names in your InteractionEventType enum)
  --funnel VIEW:1:1,CLICK:2:3,ADD_TO_CART:3:4,PURCHASE:5:5 --continue 0.45,0.4,0.35
`;

class FatalRequestError extends Error {}

function at<T>(array: readonly T[], index: number): T {
  const value = array[index];

  if (value === undefined) {
    throw new Error(`Index ${index} is out of range`);
  }

  return value;
}

function parseInteger(
  name: string,
  raw: string | undefined,
  min: number,
  max: number,
) {
  const value = Number(raw);

  if (raw === undefined || !Number.isInteger(value) || value < min || value > max) {
    throw new Error(`--${name} must be a whole number from ${min} to ${max}`);
  }

  return value;
}

function parseDecimal(
  name: string,
  raw: string | undefined,
  min: number,
  max: number,
) {
  const value = Number(raw);

  if (raw === undefined || !Number.isFinite(value) || value < min || value > max) {
    throw new Error(`--${name} must be a number from ${min} to ${max}`);
  }

  return value;
}

function parseFunnel(raw: string): FunnelStage[] {
  const stages = raw.split(",").map(part => {
    const [eventType, min, max] = part.trim().split(":");

    if (!eventType || !/^[\w-]+$/.test(eventType)) {
      throw new Error(`Funnel stage "${part}" needs an event type`);
    }

    const minValue = parseInteger(`funnel (${eventType} min)`, min, MIN_VALUE, MAX_VALUE);
    const maxValue = parseInteger(`funnel (${eventType} max)`, max, minValue, MAX_VALUE);

    return { eventType, minValue, maxValue };
  });

  if (stages.length === 0) {
    throw new Error("--funnel needs at least one stage");
  }

  return stages;
}

function parseContinueRates(raw: string, stageCount: number) {
  const transitions = stageCount - 1;
  const rates = raw
    .split(",")
    .map(value => parseDecimal("continue", value.trim(), 0, 1));

  if (transitions === 0) {
    return [];
  }

  if (rates.length === 1) {
    return Array.from({ length: transitions }, () => at(rates, 0));
  }

  if (rates.length !== transitions) {
    throw new Error(
      `--continue needs one rate or ${transitions} rates (one per funnel transition)`,
    );
  }

  return rates;
}

function readOptions(): SeedOptions | null {
  const { values } = parseArgs({
    options: {
      url: { type: "string", default: process.env.EVENTS_API_URL ?? "http://localhost:3000" },
      project: { type: "string", multiple: true },
      events: { type: "string", default: "20000" },
      users: { type: "string", default: "1000" },
      items: { type: "string", default: "500" },
      clusters: { type: "string", default: "8" },
      affinity: { type: "string", default: "0.8" },
      zipf: { type: "string", default: "1.0" },
      funnel: { type: "string", default: "CLICK:1:2,PURCHASE:4:5" },
      continue: { type: "string", default: "0.15" },
      "batch-size": { type: "string", default: String(MAX_EVENTS_PER_REQUEST) },
      concurrency: { type: "string", default: "4" },
      seed: { type: "string", default: "42" },
      "user-prefix": { type: "string", default: "user-" },
      "item-prefix": { type: "string", default: "item-" },
      "dry-run": { type: "boolean", default: false },
      help: { type: "boolean", default: false },
    },
    allowPositionals: false,
  });

  if (values.help) {
    console.log(USAGE);

    return null;
  }

  const projects = values.project ?? [];

  if (projects.length === 0) {
    throw new Error("Pass at least one --project <uuid> (see --help)");
  }

  for (const project of projects) {
    if (!UUID_PATTERN.test(project)) {
      throw new Error(`"${project}" is not a valid project UUID`);
    }
  }

  const items = parseInteger("items", values.items, 1, 1_000_000);
  const clusters = parseInteger("clusters", values.clusters, 1, 1000);

  if (clusters > items) {
    throw new Error("--clusters cannot be larger than --items");
  }

  const funnel = parseFunnel(values.funnel);

  return {
    url: values.url.replace(/\/+$/, ""),
    projects,
    eventsPerProject: parseInteger("events", values.events, 1, 50_000_000),
    users: parseInteger("users", values.users, 1, 1_000_000),
    items,
    clusters,
    affinity: parseDecimal("affinity", values.affinity, 0, 1),
    zipf: parseDecimal("zipf", values.zipf, 0, 3),
    funnel,
    continueRates: parseContinueRates(values.continue, funnel.length),
    batchSize: parseInteger("batch-size", values["batch-size"], 1, MAX_EVENTS_PER_REQUEST),
    concurrency: parseInteger("concurrency", values.concurrency, 1, 32),
    seed: parseInteger("seed", values.seed, 0, 2 ** 31),
    userPrefix: values["user-prefix"],
    itemPrefix: values["item-prefix"],
    dryRun: values["dry-run"],
  };
}

// Small seeded generator (mulberry32): the same seed always produces the same events
function createRng(seed: number): Rng {
  let state = seed >>> 0;

  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);

    return ((t ^ (t >>> 14)) >>> 0) / 4_294_967_296;
  };
}

function buildCdf(weights: readonly number[]) {
  const total = weights.reduce((sum, weight) => sum + weight, 0);
  let running = 0;

  return weights.map(weight => {
    running += weight / total;

    return running;
  });
}

// Index drawn in proportion to the weights the cdf was built from
function sampleCdf(cdf: readonly number[], rng: Rng) {
  const target = rng();
  let low = 0;
  let high = cdf.length - 1;

  while (low < high) {
    const middle = (low + high) >>> 1;

    if (at(cdf, middle) >= target) {
      high = middle;
    } else {
      low = middle + 1;
    }
  }

  return low;
}

interface World {
  userCdf: number[];
  primaryCluster: number[];
  secondaryCluster: number[];
  itemsByCluster: number[][];
  clusterCdfs: number[][];
}

function buildWorld(options: SeedOptions, rng: Rng): World {
  // Item 0 is the most popular. Spreading items over clusters by index keeps every
  // cluster stocked with a mix of popular and rare items
  const itemWeights = Array.from(
    { length: options.items },
    (_, rank) => 1 / (rank + 1) ** options.zipf,
  );
  const itemsByCluster: number[][] = Array.from(
    { length: options.clusters },
    () => [],
  );

  for (let item = 0; item < options.items; item += 1) {
    itemsByCluster[item % options.clusters]?.push(item);
  }

  const primaryCluster: number[] = [];
  const secondaryCluster: number[] = [];

  for (let user = 0; user < options.users; user += 1) {
    const primary = Math.floor(rng() * options.clusters);
    const offset = 1 + Math.floor(rng() * Math.max(1, options.clusters - 1));

    primaryCluster.push(primary);
    secondaryCluster.push((primary + offset) % options.clusters);
  }

  return {
    // A few heavy users and a long tail of light ones
    userCdf: buildCdf(
      Array.from(
        { length: options.users },
        (_, rank) => 1 / (rank + 1) ** USER_ACTIVITY_SKEW,
      ),
    ),
    primaryCluster,
    secondaryCluster,
    itemsByCluster,
    clusterCdfs: itemsByCluster.map(members =>
      buildCdf(members.map(item => at(itemWeights, item))),
    ),
  };
}

function pickItem(world: World, user: number, options: SeedOptions, rng: Rng) {
  const roll = rng();
  const primary = at(world.primaryCluster, user);
  const secondary = at(world.secondaryCluster, user);
  let cluster: number;

  if (roll < options.affinity * 0.75) {
    cluster = primary;
  } else if (roll < options.affinity) {
    cluster = secondary;
  } else {
    cluster = Math.floor(rng() * options.clusters);
  }

  const members = at(world.itemsByCluster, cluster);
  const position = sampleCdf(at(world.clusterCdfs, cluster), rng);

  return {
    itemIndex: at(members, position),
    liked: cluster === primary || cluster === secondary,
  };
}

function formatId(prefix: string, index: number, count: number) {
  return `${prefix}${String(index + 1).padStart(String(count).length, "0")}`;
}

// One interaction can produce several events (a click, then a purchase), like a real funnel
function* generateProjectEvents(
  projectId: string,
  options: SeedOptions,
  rng: Rng,
): Generator<SeedEvent> {
  const world = buildWorld(options, rng);
  const lastStage = options.funnel.length - 1;
  let produced = 0;

  while (produced < options.eventsPerProject) {
    const user = sampleCdf(world.userCdf, rng);
    const { itemIndex, liked } = pickItem(world, user, options, rng);
    const userId = formatId(options.userPrefix, user, options.users);
    const itemId = formatId(options.itemPrefix, itemIndex, options.items);
    // Items in a user's own taste convert more often than the rest
    const boost = liked ? 1.5 : 0.5;
    let stage = 0;
    let advancing = true;

    while (advancing) {
      const current = at(options.funnel, stage);

      yield {
        projectId,
        userId,
        itemId,
        eventType: current.eventType,
        interactionValue:
          current.minValue +
          Math.floor(rng() * (current.maxValue - current.minValue + 1)),
      };
      produced += 1;

      if (produced >= options.eventsPerProject) {
        return;
      }

      const rate =
        stage < lastStage
          ? Math.min(0.95, at(options.continueRates, stage) * boost)
          : 0;

      advancing = rng() < rate;

      if (advancing) {
        stage += 1;
      }
    }
  }
}

function summarize(events: readonly SeedEvent[]) {
  const byType = new Map<string, { count: number; valueSum: number }>();
  const users = new Set<string>();
  const items = new Set<string>();

  for (const event of events) {
    const entry = byType.get(event.eventType) ?? { count: 0, valueSum: 0 };

    entry.count += 1;
    entry.valueSum += event.interactionValue;
    byType.set(event.eventType, entry);
    users.add(`${event.projectId}:${event.userId}`);
    items.add(`${event.projectId}:${event.itemId}`);
  }

  console.log(
    `Generated ${events.length} events for ${users.size} users and ${items.size} items`,
  );

  for (const [eventType, { count, valueSum }] of byType) {
    console.log(
      `  ${eventType.padEnd(14)} ${String(count).padStart(8)}  avg value ${(valueSum / count).toFixed(2)}`,
    );
  }
}

function createdCount(payload: unknown, fallback: number) {
  if (payload !== null && typeof payload === "object" && "data" in payload) {
    const { data } = payload as { data: unknown };

    if (Array.isArray(data)) {
      return data.length;
    }
  }

  return fallback;
}

// Retries network errors and 408/425/429/5xx with backoff. The API has no idempotency key,
// so a retry after a lost response can store a batch twice: harmless for training data
async function postBatch(
  endpoint: string,
  headers: Record<string, string>,
  events: SeedEvent[],
) {
  const body = JSON.stringify({ events });
  let lastProblem = "unknown error";

  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    try {
      const response = await fetch(endpoint, {
        method: "POST",
        headers,
        body,
        signal: AbortSignal.timeout(60_000),
      });

      if (response.ok) {
        const payload: unknown = await response.json();

        return createdCount(payload, events.length);
      }

      const text = (await response.text()).slice(0, 500);

      if (!RETRYABLE_STATUSES.has(response.status)) {
        throw new FatalRequestError(`HTTP ${response.status}: ${text}`);
      }

      lastProblem = `HTTP ${response.status}: ${text}`;
    } catch (error) {
      if (error instanceof FatalRequestError) {
        throw error;
      }

      lastProblem = error instanceof Error ? error.message : String(error);
    }

    if (attempt < MAX_ATTEMPTS) {
      await sleep(Math.min(8000, 250 * 2 ** attempt) + Math.floor(Math.random() * 250));
    }
  }

  throw new Error(`Gave up after ${MAX_ATTEMPTS} attempts: ${lastProblem}`);
}

// Runs the tasks with a fixed number of workers and stops handing out work after a failure
async function runPool(
  total: number,
  concurrency: number,
  task: (index: number) => Promise<void>,
) {
  let next = 0;
  let failure: { error: unknown } | null = null;

  const workers = Array.from({ length: Math.min(concurrency, total) }, async () => {
    while (failure === null) {
      const index = next;

      next += 1;

      if (index >= total) {
        return;
      }

      try {
        await task(index);
      } catch (error) {
        failure ??= { error };
      }
    }
  });

  await Promise.all(workers);

  if (failure !== null) {
    throw (failure as { error: unknown }).error;
  }
}

async function main() {
  const options = readOptions();

  if (!options) {
    return;
  }

  const rng = createRng(options.seed);
  const events: SeedEvent[] = [];

  for (const projectId of options.projects) {
    events.push(...generateProjectEvents(projectId, options, rng));
  }

  summarize(events);

  if (options.dryRun) {
    console.log("\nDry run: nothing was sent. First events:");
    console.log(JSON.stringify(events.slice(0, 3), null, 2));

    return;
  }

  const batches: SeedEvent[][] = [];

  for (let start = 0; start < events.length; start += options.batchSize) {
    batches.push(events.slice(start, start + options.batchSize));
  }

  const endpoint = `${options.url}/events`;
  const headers: Record<string, string> = { "Content-Type": "application/json" };

  if (process.env.API_TOKEN) {
    headers.Authorization = `Bearer ${process.env.API_TOKEN}`;
  }

  console.log(
    `\nSending ${events.length} events in ${batches.length} requests to ${endpoint} (concurrency ${options.concurrency})`,
  );

  const startedAt = Date.now();
  let stored = 0;
  let completed = 0;

  await runPool(batches.length, options.concurrency, async index => {
    const batch = at(batches, index);
    const created = await postBatch(endpoint, headers, batch);

    if (created !== batch.length) {
      console.warn(`Request ${index + 1}: sent ${batch.length}, API stored ${created}`);
    }

    stored += created;
    completed += 1;

    if (completed % 5 === 0 || completed === batches.length) {
      const seconds = (Date.now() - startedAt) / 1000;

      console.log(
        `  ${completed}/${batches.length} requests, ${stored} events stored (${Math.round(stored / seconds)} events/s)`,
      );
    }
  });

  console.log(
    `\nDone: ${stored} events stored in ${((Date.now() - startedAt) / 1000).toFixed(1)}s`,
  );
}

main().catch((error: unknown) => {
  console.error(`\nFailed: ${error instanceof Error ? error.message : String(error)}`);
  process.exitCode = 1;
});
