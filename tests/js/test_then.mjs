// The home at one minute of a day (static/app/then.js), on a small made-up day.
import test from "node:test";
import assert from "node:assert/strict";
import { homeAt, askedAt, changesOf, clock, minuteOf } from "../../vestibule/static/app/then.js";

const lane = (room, x = {}) => ({ room, people: [], activities: [], pets: [], points: [], ...x });
const day = (x = {}) => ({
  length: 1440, upto: 1200, shift: null, asked: [{ a: 560.5, agent: "hermes", name: "Hermes", asked: "Is anyone home?", ok: true }],
  lanes: [
    lane("kitchen", {
      people: [{ a: 540, b: 600, count: 3, live: false, steps: [[540, 1], [555, 3], [580, 2]] }],
      activities: [{ a: 545, b: 590, subject: "cooking", live: false }],
      points: [{ a: 550, text: "The keys turned up on the counter" }],
    }),
    lane("living room", {
      people: [{ a: 1100, b: 1200, count: 2, live: true, steps: [[1100, 2]] }],
      pets: [{ a: 0, b: 1200, subject: "dog", live: true, steps: [[0, "sleeping"], [560, "sitting"], [700, ""]] }],
    }),
  ],
  ...x,
});
const [kitchen, living] = [(m, d = day()) => homeAt(d, m)[0], (m, d = day()) => homeAt(d, m)[1]];

test("how many people there were at that minute, not the most there were", () => {
  assert.deepEqual([539.9, 540, 554, 555, 579, 580, 599.9, 600].map((m) => kitchen(m).people), [0, 1, 1, 3, 3, 2, 2, 0]);
});

test("what they did then, and what the dog did", () => {
  assert.deepEqual([kitchen(544).doing, kitchen(545).doing, kitchen(590).doing], [[], ["cooking"], []]);
  assert.deepEqual([0, 559, 560, 700].map((m) => living(m).pets[0].doing), ["sleeping", "sleeping", "sitting", ""]);
});

test("what's still going on is there until now, and a past day runs to midnight", () => {
  assert.equal(living(1200).people, 2);
  const past = day({ upto: 1440, lanes: [lane("bedroom", { people: [{ a: 1380, b: 1440, count: 2, live: false, steps: [[1380, 2]] }] })] });
  assert.equal(homeAt(past, 1440)[0].people, 2);
});

test("what happened is in the picture for a moment", () => {
  assert.deepEqual([549, 550, 551.9, 552].map((m) => kitchen(m).news.length), [0, 1, 1, 0]);
  assert.deepEqual([560, 561, 563].map((m) => askedAt(day(), m).map((x) => x.name)), [[], ["Hermes"], []]);
});

test("a step for each change, in order, from midnight to now", () => {
  const steps = changesOf(day());
  assert.deepEqual(steps, [0, 540, 545, 550, 555, 560.5, 580, 590, 600, 700, 1100, 1200]);
  assert.deepEqual(changesOf(day({ lanes: [], asked: [] })), [0, 1200]);
});

test("the clock, also when it jumps", () => {
  assert.deepEqual([0, 60, 719, 720, 880, 1439].map((m) => clock(day(), m)), ["12:00 am", "1:00 am", "11:59 am", "12:00 pm", "2:40 pm", "11:59 pm"]);
  const spring = day({ length: 1380, shift: [120, 60], upto: 1380 }), autumn = day({ length: 1500, shift: [120, -60], upto: 1500 });
  assert.deepEqual([clock(spring, 119), clock(spring, 120), clock(autumn, 120), clock(autumn, 1499)], ["1:59 am", "3:00 am", "1:00 am", "11:59 pm"]);
  assert.equal(kitchen(minuteOf(day(), "09:00:00")).people, 1);                 // a link to a moment shows it begun
  assert.equal(minuteOf(day(), "14:40:30").toFixed(2), "880.56");
  assert.deepEqual([minuteOf(spring, "14:40"), minuteOf(autumn, "14:40"), minuteOf(day(), "14:40"), minuteOf(day(), "23:00"), minuteOf(day(), "now")], [820, 940, 880, 1200, null]);
});
