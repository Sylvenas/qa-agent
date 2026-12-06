export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  const m = net.mark();
  await page.getByRole("button", { name: "New" }).click();
  const d = page.getByRole("dialog", { name: "New Item" });
  await d.getByLabel("Name").fill(name("新问题"));
  await d.getByRole("button", { name: "Save" }).dblclick();
  await net.wait(m, { method: "POST", path: "/api/item/create" });
  await expect.poll(() => net.find(m, "/api/item/create").length, { timeout: 1500 }).toBe(1);
});
await step("s2", async () => {
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Things", { timeout: 1000 });
});
};
