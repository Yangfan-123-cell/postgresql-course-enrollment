import { expect, test } from "@playwright/test";

test("批量提交跳过冲突课，候补不计学分，冲突课可单独择一", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("账号", { exact: true }).fill("S0001");
  await page.getByLabel("密码", { exact: true }).fill("Passw0rd!");
  await page.getByRole("button", { name: "登录", exact: true }).click();

  const add = (name: string) =>
    page.locator(".course-card").filter({ hasText: name })
      .getByRole("button", { name: "加入选课单" }).click();
  await add("高级数据库系统");
  await add("机器学习");
  await add("分布式系统");
  await page.getByRole("button", { name: "下一页" }).click();
  await add("并发编程");
  await page.getByRole("link", { name: /选课单/ }).first().click();

  // 两门课同在周一第 1–2 节，另两门各 3 学分，其中机器学习已满。
  const batch = page.getByRole("button", { name: /一键提交/ });
  const projected = page.locator(".stat-tile").filter({ hasText: "预计总学分" });
  await expect(page.locator(".cart-card.is-conflict")).toHaveCount(2);
  await expect(batch).toHaveText("一键提交 (2)");
  await expect(projected.locator("strong")).toContainText("6 /");
  await batch.click();
  await expect(page.getByRole("status")).toContainText("1 门选课成功，1 门进入候补");
  await expect(batch).toBeDisabled();
  await expect(projected.locator("strong")).toContainText("3 /");
  await expect(page.locator(".cart-card").filter({ hasText: "机器学习" }))
    .toContainText("候补中");

  await page.locator(".cart-card").filter({ hasText: "CS301" })
    .getByRole("button", { name: "提交选课" }).click();
  const other = page.locator(".cart-card").filter({ hasText: "CS312" });
  await expect(other).toContainText("与已选课程《高级数据库系统》时间冲突");
  await expect(other.getByRole("button", { name: "提交选课" })).toBeDisabled();
  await expect(projected.locator("strong")).toContainText("7 /");
  await expect(batch).toBeDisabled();

  await page.getByRole("link", { name: "每周课表", exact: true }).click();
  await expect(page.locator(".notice")).toContainText("并发编程");
  await expect(page.locator(".timetable-course").filter({ hasText: "并发编程" })).toHaveCount(0);
  await expect(page.locator(".timetable-course").filter({ hasText: "高级数据库系统" })).toBeVisible();
});
