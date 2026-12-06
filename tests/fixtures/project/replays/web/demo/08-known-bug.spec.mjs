export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  await expect(page.getByRole("heading", { name: "Items" })).toBeVisible();
});
await step("s2", async () => {
  const m = net.mark();
  await page.getByRole("button", { name: "New" }).click();
  const d = page.getByRole("dialog", { name: "New Item" });
  await d.getByLabel("Name").fill(name("连点"));
  await d.getByRole("button", { name: "Save" }).dblclick();
  await net.wait(m, "/api/item/create");
  await expect.poll(() => net.find(m, "/api/item/create").length, { timeout: 1500 }).toBe(1);
});
};
