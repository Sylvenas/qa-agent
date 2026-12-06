export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  const m = net.mark();
  await page.getByRole("button", { name: "New" }).click();
  const d = page.getByRole("dialog", { name: "New Item" });
  await d.getByLabel("Name").fill(name("A"));
  await d.getByRole("button", { name: "Save" }).click();
  const [r] = await net.wait(m, { method: "POST", path: "/api/item/create" });
  expect(r.body).toMatchObject({ name: name("A") });
  expect(r.res.code).toBe(0);
});
await step("s2", async () => {
  await expect(page.getByRole("listitem").filter({ hasText: name("A") })).toBeVisible();
});
};
