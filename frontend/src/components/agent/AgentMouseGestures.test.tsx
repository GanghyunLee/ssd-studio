import { fireEvent, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { AgentMouseGestures } from "./AgentMouseGestures";

type Offset = [number, number];

function draw(moves: Offset[], release: Offset) {
  const reset = vi.fn();
  const previous = vi.fn();
  const next = vi.fn();
  const { container } = render(
    <aside>
      <AgentMouseGestures navigation={{ previous, next }} />
      <div className="ss-chat">
        <header><button aria-label="새 대화" onClick={reset} /></header>
        <div className="alc-messages" />
      </div>
    </aside>,
  );
  const list = container.querySelector<HTMLElement>(".alc-messages")!;
  Object.defineProperty(list, "scrollHeight", { value: 700 });
  const position = ([x, y]: Offset) => ({ clientX: 100 + x, clientY: 100 + y });
  fireEvent.mouseDown(list, { button: 2, buttons: 2, ...position([0, 0]) });
  for (const point of moves) fireEvent.mouseMove(list, { buttons: 2, ...position(point) });
  const preview = container.querySelector(".ss-agent-gesture span")?.textContent;
  expect(reset).not.toHaveBeenCalled();
  expect(previous).not.toHaveBeenCalled();
  expect(next).not.toHaveBeenCalled();
  fireEvent.mouseUp(list, { button: 2, ...position(release) });
  return { reset, previous, next, preview, scrollTop: list.scrollTop };
}

it.each([-1, 1])("switches on release of a slightly tilted horizontal stroke (%i)", (direction) => {
  const result = draw([[direction * 40, -8], [direction * 70, -15]], [direction * 75, -14]);
  expect(result.preview).toBe(direction < 0 ? "이전 대화" : "다음 대화");
  expect(result.previous).toHaveBeenCalledTimes(direction < 0 ? 1 : 0);
  expect(result.next).toHaveBeenCalledTimes(direction > 0 ? 1 : 0);
  expect(result.reset).not.toHaveBeenCalled();
  expect(result.scrollTop).toBe(0);
});

it.each<[string, Offset[], Offset]>([
  ["short flick", [[1, 25], [25, 26]], [26, 26]],
  ["rounded corner", [[6, 40], [17, 61], [36, 75], [79, 84]], [80, 84]],
  ["tilted legs", [[-24, 65], [52, 99]], [55, 99]],
  ["upward finish", [[3, 44], [66, 19]], [68, 18]],
  ["small hook at release", [[0, 70], [90, 70]], [84, 61]],
])("opens a new conversation with %s", (_, moves, release) => {
  const result = draw(moves, release);
  expect(result.preview).toBe("새 대화");
  expect(result.reset).toHaveBeenCalledOnce();
  expect(result.scrollTop).toBe(0);
});

it.each<[string, Offset[], Offset]>([
  ["straight diagonal", [[30, 30]], [80, 80]],
  ["shallow bend", [[30, 44]], [80, 80]],
  ["right then down", [[48, 0]], [48, 60]],
  ["backtracking", [[0, 70], [60, 70]], [30, 70]],
  ["extra stroke", [[0, 70], [100, 70]], [100, 105]],
  ["zigzag on the first leg", [[-44, 50], [0, 100]], [80, 100]],
  ["zigzag on the second leg", [[0, 90], [60, 30]], [120, 90]],
  ["long zigzag", [[0, 90], [60, 40], [120, 90]], [180, 40]],
  ["zigzag across a sloping leg", [[0, 90], [40, 58], [80, 86], [120, 34], [160, 62]], [200, 30]],
  ["downward zigzag", [[-48, 50], [0, 100], [-48, 150]], [0, 200]],
  ["tiny drag", [[1, 15]], [16, 16]],
  ["short left drag", [[-15, 1]], [-25, 2]],
  ["left then right", [[-90, 0]], [-40, 0]],
  ["right then left", [[90, 0]], [40, 0]],
  ["left zigzag", [[-35, 27]], [-70, 0]],
])("ignores %s", (_, moves, release) => {
  const result = draw(moves, release);
  expect(result.reset).not.toHaveBeenCalled();
  expect(result.previous).not.toHaveBeenCalled();
  expect(result.next).not.toHaveBeenCalled();
  expect(result.scrollTop).toBe(0);
});

it("scrolls to the latest message for a slightly slanted downward stroke", () => {
  const result = draw([[10, 40], [24, 90]], [26, 96]);
  expect(result.preview).toBe("최신 메시지로 이동");
  expect(result.reset).not.toHaveBeenCalled();
  expect(result.scrollTop).toBe(700);
});
