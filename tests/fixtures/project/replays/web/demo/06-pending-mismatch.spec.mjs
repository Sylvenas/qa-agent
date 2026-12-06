export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  await expect(page.getByRole("heading", { name: "Items" })).toBeVisible();
});
await step("s2", async () => {
  await expect(page.getByRole("heading", { name: "Things" })).toBeVisible({ timeout: 1000 });
});
await step("s3", async () => {
  await expect(page.getByRole("heading", { name: "Items" })).toBeVisible();
});
};
