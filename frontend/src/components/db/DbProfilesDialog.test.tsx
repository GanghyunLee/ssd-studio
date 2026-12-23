import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { jsonResponse, renderStudio } from "../../test/harness";
import { DbWorkspace } from "./DbWorkspace";

const db = "/api/studio/db";
const profiles = `${db}/profiles`;
const input = {
  name: "Reports", engine: "mysql", host: "db.example", port: 3306, database: "sales", username: "reader", tls: true,
};
const profile = { ...input, id: "reports", revision: 2, credential_status: "empty" };
const saved = { ...profile, credential_status: "saved" };
const source = { id: "s1", profile_id: profile.id, name: profile.name, engine: profile.engine, tls: true };
const workspace = <DbWorkspace workspace={null} active agentVisible={false} agentHost={null} />;
const button = (name: string) => screen.findByRole("button", { name });
const picker = () => screen.getByRole("combobox", { name: "데이터 소스" });
const password = () => screen.getByLabelText("비밀번호");

describe("DB connection profiles", () => {
  it("saves without connecting, then retries a failed connection with explicit password storage", async () => {
    const user = userEvent.setup();
    let attempt = 0;
    const { calls } = renderStudio(workspace, { routes: {
      [`GET ${db}/sources`]: [],
      [`GET ${profiles}`]: [],
      [`POST ${profiles}`]: profile,
      [`POST ${profiles}/reports/connect`]: () => ++attempt === 1
        ? jsonResponse({ error: { code: "unavailable", message: "연결 실패" } }, 503) : source,
    } });
    await user.click(await button("연결 프로필"));
    await user.click(await button("새 프로필"));
    expect(screen.queryByLabelText("비밀번호")).toBeNull();
    await user.type(screen.getByLabelText("이름"), input.name);
    await user.type(screen.getByLabelText("호스트"), input.host);
    await user.type(screen.getByLabelText("데이터베이스"), input.database);
    await user.type(screen.getByLabelText("사용자 이름"), input.username);
    await user.click(await button("저장"));
    expect(await screen.findByLabelText("저장된 프로필")).toHaveValue(profile.id);
    expect(calls.filter(({ method }) => method === "POST").map(({ body }) => body)).toEqual([input]);
    expect(screen.getByLabelText("비밀번호 저장")).not.toBeChecked();
    await user.type(password(), "bad-secret");
    await user.click(await button("연결"));
    expect(await screen.findByRole("alert")).toHaveTextContent("연결 실패");
    expect(password()).toHaveValue("");
    expect(picker()).toHaveValue("");
    await user.type(password(), "test-secret");
    await user.click(screen.getByLabelText("비밀번호 저장"));
    await user.click(await button("연결"));
    await waitFor(() => expect(picker()).toHaveValue(source.id));
    expect(await button("테이블 불러오기")).toBeEnabled();
    expect(screen.getByLabelText("SQL")).toBeVisible();
    expect(calls.filter(({ path }) => path.endsWith("/connect")).map(({ body }) => body)).toEqual([
      { revision: 2, password: "bad-secret" }, { revision: 2, password: "test-secret", save_password: true },
    ]);
    for (const storage of [window.localStorage, window.sessionStorage]) expect(JSON.stringify(storage)).not.toContain("-secret");
  });

  it("reuses a saved password, keeps the active source on conflict and clears it after editing", async () => {
    const user = userEvent.setup();
    const edited = { ...profile, host: "db2.example", revision: 3 };
    let attempt = 0;
    const { calls } = renderStudio(workspace, { routes: {
      [`GET ${db}/sources`]: [],
      [`GET ${profiles}`]: [saved],
      [`POST ${profiles}/reports/connect`]: source,
      [`PUT ${profiles}/reports`]: () => ++attempt === 1
        ? jsonResponse({ error: { code: "conflict", message: "사용 중" } }, 409) : edited,
      [`DELETE ${profiles}/reports`]: () => new Response(null, { status: 204 }),
    } });
    await user.click(await button("연결 프로필"));
    expect(await screen.findByLabelText("저장된 비밀번호 사용")).toBeChecked();
    expect(screen.queryByLabelText("비밀번호")).toBeNull();
    await user.click(await button("연결"));
    await waitFor(() => expect(picker()).toHaveValue(source.id));
    expect(calls.find(({ path }) => path.endsWith("/connect"))?.body).toEqual({ revision: 2 });
    await user.click(await button("연결 프로필"));
    await user.click(await button("편집"));
    expect(screen.getByLabelText("호스트")).toHaveValue(input.host);
    expect(screen.getByLabelText("사용자 이름")).toHaveValue(input.username);
    expect(screen.getByLabelText("TLS 사용")).toBeChecked();
    await user.clear(screen.getByLabelText("호스트"));
    await user.type(screen.getByLabelText("호스트"), edited.host);
    await user.click(await button("저장"));
    expect(await screen.findByRole("alert")).toHaveTextContent("사용 중");
    expect(picker()).toHaveValue(source.id);
    await user.click(await button("저장"));
    expect(await screen.findByLabelText("비밀번호")).toHaveValue("");
    expect(picker()).toHaveValue("");
    expect(screen.queryByLabelText("SQL")).toBeNull();
    expect(calls.find(({ method }) => method === "PUT")).toMatchObject({ search: "?revision=2", body: { ...input, host: edited.host } });
    await user.click(await button("삭제"));
    await user.click(await button("프로필 삭제"));
    expect(await screen.findByText("저장된 프로필이 없습니다.")).toBeVisible();
    expect(calls.find(({ method }) => method === "DELETE")).toMatchObject({ search: "?revision=3" });
  });

  it("resets credentials on profile change and forgets a password without removing the active source", async () => {
    const user = userEvent.setup();
    const other = { ...profile, id: "other", name: "Other", credential_status: "unavailable" };
    const { calls } = renderStudio(workspace, { routes: {
      [`GET ${db}/sources`]: [source],
      [`GET ${profiles}`]: [other, saved],
      [`DELETE ${profiles}/reports/credential`]: () => new Response(null, { status: 204 }),
      [`POST ${profiles}/reports/connect`]: { ...source, id: "s2" },
    } });
    await screen.findByRole("option", { name: "Reports · MySQL" });
    await user.selectOptions(picker(), source.id);
    await user.click(await button("연결 프로필"));
    await user.click(await screen.findByLabelText("저장된 비밀번호 사용"));
    expect(screen.getByLabelText("새 비밀번호로 교체")).not.toBeChecked();
    await user.type(password(), "unused");
    await user.selectOptions(screen.getByLabelText("저장된 프로필"), other.id);
    expect(password()).toHaveValue("");
    expect(screen.queryByLabelText("비밀번호 저장")).toBeNull();
    await user.selectOptions(screen.getByLabelText("저장된 프로필"), saved.id);
    await user.click(await button("저장된 비밀번호 삭제"));
    await user.click(await button("비밀번호 삭제"));
    expect(await screen.findByLabelText("비밀번호 저장")).not.toBeChecked();
    expect(picker()).toHaveValue(source.id);
    expect(calls.find(({ method }) => method === "DELETE")).toMatchObject({ search: "?revision=2" });
    await user.type(password(), "manual");
    await user.click(await button("다시 연결"));
    await waitFor(() => expect(picker()).toHaveValue("s2"));
    expect(screen.getAllByRole("option", { name: "Reports · MySQL" })).toHaveLength(1);
  });
});
