import assert from "node:assert/strict";
import * as b from "../supabase/functions/_shared/billing.ts";
assert.deepEqual(b.planFromSum(199), {plan:"insiders", period:"monthly"});
assert.deepEqual(b.planFromSum(3990), {plan:"pro", period:"yearly"});
assert.equal(b.planFromSum(150), null);
const now = new Date("2026-12-09T12:00:00Z");
assert.equal(b.extendEnd(null, "monthly", now), "2027-01-09T12:00:00.000Z");
assert.equal(b.extendEnd("2027-01-20T00:00:00Z", "monthly", now), "2027-02-20T00:00:00.000Z");  // early renewal keeps remaining days
assert.equal(b.extendEnd("2026-01-01T00:00:00Z", "yearly", now), "2027-12-09T12:00:00.000Z");   // lapsed: from now
const nested = b.nestForm([["status","1"],["data[transactionId]","555"],["data[sum]","399"],["data[customFields][cField1]","u-1"],["data[customFields][cField2]","pro"]]);
assert.equal(b.deepFind(nested, ["transactionId"]), "555");
assert.equal(b.deepFind(nested, ["cField1"]), "u-1");
assert.equal(b.deepFind(nested, ["status"]), "1");
assert.deepEqual(b.flatData(nested), {transactionId:"555", sum:"399"});
assert.equal(b.deepFind({webhookKey:"x", paymentSum:199, directDebitId:"123", payerEmail:"A@b.co"}, ["sum","paymentSum"]), "199");
assert.ok(b.validFullName("ישראל ישראלי")); assert.ok(!b.validFullName("Avi"));
assert.equal(b.normPhone("+972-52-123-4567"), "0521234567"); assert.equal(b.normPhone("031234567"), null);
assert.equal(b.plainText("Lord's Alerts: פרו!"), "Lord s Alerts פרו");
assert.ok(b.safeEqual("abc","abc")); assert.ok(!b.safeEqual("abc","abd")); assert.ok(!b.safeEqual("abc","ab"));
const mine = b.pricesFrom({news:{m:89,y:890}, pro:{m:"1", y:5}, x:{m:3}});
assert.deepEqual([mine.news, mine.pro, b.PRICES.news], [{monthly:89, yearly:890}, {monthly:399, yearly:3990}, {monthly:99, yearly:990}]);   // a price that makes no sense keeps ours
assert.deepEqual(b.pricesFrom(null), b.PRICES);
assert.equal(b.discounted(99, 20), 79.2); assert.equal(b.discounted(99, 100), 99);
assert.ok(b.isGift("gift") && b.isGift("tester") && !b.isGift("123") && !b.isGift(null));
console.log("billing tests OK");
