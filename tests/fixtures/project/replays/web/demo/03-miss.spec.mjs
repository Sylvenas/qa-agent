export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  await page.getByRole("button", { name: "Nope" }).click({ timeout: 1000 });
  expect(1).toBe(1);
});
};
