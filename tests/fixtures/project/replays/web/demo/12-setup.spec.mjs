export default async ({ page, step, expect, setup }) => {
await step("s1", async () => {
  await expect(page.getByRole("heading")).toHaveText(setup.d.name);
  expect(setup.d.id).toBeGreaterThan(0);
});
};
