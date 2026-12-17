# 杨帆 · 学生端与教务管理前端

使用 Vue 3、TypeScript、Vite、Pinia、Vue Router 和 Axios。业务页面通过 `src/api/` 访问接口，选课单和周课表共用 `TimetableGrid`。

## 运行与检查

以下命令用于 Windows PowerShell，工作目录为 `frontend`。本次验证使用 Node.js 24.14.1，依赖版本由 `package-lock.json` 锁定。

```powershell
npm ci
npm run dev:mock
```

打开 `http://127.0.0.1:5173`。学生演示账号 `S0001`（杨帆）、`S0002`，管理员账号 `admin`，密码均为 `Passw0rd!`。页面顶部始终标记 Mock 演示。演示数据存在当前浏览器页面内存中，整页刷新会重置选课数据；路由切换不会重置。

```powershell
# 真实 API 模式，默认代理 localhost:8000
npm run dev
# TypeScript 检查及生产打包
npm run build
# 浏览器交互测试，默认使用已安装的 Microsoft Edge
npm test
```

没有 Edge 的环境可将 `playwright.config.ts` 的 `channel` 改为已安装浏览器，或安装 Playwright Chromium 后移除 `channel`。测试会自行启动 mock 开发服务器，固定端口 5173；运行测试前请关闭使用同一端口的真实 API 开发服务器。

后端地址可通过 `.env.local` 中的 `API_PROXY_TARGET` 调整，API 前缀由 `VITE_API_BASE_URL` 控制，参考 `.env.example`。生产部署需将 `/api` 反向代理至后端，并将前端路由回退到 `index.html`。默认生产构建不加载 mock 模块；不要以 mock mode 构建交付物。

## 已交付页面

| 路径            | 内容                                                                                  |
| --------------- | ------------------------------------------------------------------------------------- |
| `/login`        | 登录、失败提示、会话恢复、退出与过期重定向                                            |
| `/hall`         | 学期、关键词、院系名称、余位筛选、分页、201/202/错误三态                               |
| `/cart`         | 意向课收藏、批量冲突检查、学分预估与逐门提交 |
| `/overview`     | 学分统计、院系分布和学期日程 |
| `/sections/:id` | 课程详情、时间、容量、候补选项、冲突详情                                              |
| `/my-courses`   | 课程、学分、选课时间、确认退课与刷新                                                  |
| `/waitlist`     | 排位、容量、确认放弃候补、晋升后状态刷新                                              |
| `/timetable`    | 周一至周日、1–12 节，服务端颜色与跨节次布局                                           |
| `/admin`        | 课程创建/编辑/归档，教学班创建/编辑、多段排课校验、名单分页及 CSV 下载、选课开放/关闭 |

学生与管理员有独立路由守卫，token 使用 sessionStorage 并通过 Axios 添加 Bearer 头。按钮提交期间禁用，错误展示服务端消息。院系下拉选项位于 `src/views/config.ts`，对应后端默认的 `department_names` 配置。课程编辑保留原院系。

## 验证结果（2026-12-17）

- 运行 `npm run build` 通过类型检查与生产打包。
- 运行 `npm test` 通过 7 组 Edge 和 MSW 浏览器用例。新增用例检查批量提交的冲突筛除、候补学分、单独择一及正式课表显示。
- 联调使用 FastAPI 和 PostgreSQL 16.16。两个学生账号分别执行排队与退课，验证旧页面取消候补时的 409 提示、晋升后的课程名单以及管理员导出 CSV 的来源字段。
