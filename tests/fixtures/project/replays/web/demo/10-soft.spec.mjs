export default async ({ page, step, expect, net, name }) => {
await step("s1", async () => {
  expect.soft(1, "soft 的检查").toBe(2);
  expect(1).toBe(1);
});
};
