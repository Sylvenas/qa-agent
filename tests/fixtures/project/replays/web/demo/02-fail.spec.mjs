export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  await expect(page.getByRole("heading", { name: "Things" })).toBeVisible({ timeout: 1000 });
});
};
