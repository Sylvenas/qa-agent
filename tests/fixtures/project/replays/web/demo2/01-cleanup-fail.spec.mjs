export default async ({ page, step, expect, cleanup }) => {
await step("s1", async () => {
  await expect(page.getByRole("heading", { name: "Items" })).toBeVisible();
});
cleanup("还原设置", () => false);
};
