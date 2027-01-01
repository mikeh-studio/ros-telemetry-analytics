import { Info } from "@phosphor-icons/react";
import { useEffect, useId, useRef } from "react";
import { origins } from "./metrics";

// Keep the trigger reachable for a second tap, including on short screens.
function place(button, panel) {
  const rect = button.getBoundingClientRect();
  if (rect.bottom <= 0 || rect.top >= window.innerHeight) {
    panel.hidePopover();
    return;
  }
  const above = rect.top - 17,
    below = window.innerHeight - rect.bottom - 17;
  const up = above >= panel.scrollHeight + 2 || above > below;
  panel.style.maxHeight = Math.max(80, up ? above : below) + "px";
  panel.style.left =
    Math.max(
      10,
      Math.min(
        window.innerWidth - panel.offsetWidth - 10,
        rect.left + (rect.width - panel.offsetWidth) / 2,
      ),
    ) + "px";
  panel.style.top =
    (up ? rect.top - panel.offsetHeight - 7 : rect.bottom + 7) + "px";
}

export default function MetricHelp({ metric, readings }) {
  const id = useId();
  const button = useRef(null),
    tip = useRef(null),
    timer = useRef(null);
  const pinned = useRef(false);
  const cancel = () => clearTimeout(timer.current);
  const show = () => {
    cancel();
    tip.current.showPopover();
    place(button.current, tip.current);
  };
  const leave = () => {
    cancel();
    timer.current = setTimeout(() => {
      if (!pinned.current && document.activeElement !== button.current)
        tip.current?.hidePopover();
    }, 150);
  };

  useEffect(() => {
    const panel = tip.current;
    const trigger = button.current;
    const layout = () => {
      if (panel.matches(":popover-open")) place(trigger, panel);
    };
    const stop = () => {
      cancel();
      pinned.current = false;
      window.removeEventListener("resize", layout);
      window.removeEventListener("scroll", layout, true);
    };
    const toggle = (event) => {
      if (event.newState === "closed") return stop();
      window.addEventListener("resize", layout);
      window.addEventListener("scroll", layout, true);
    };
    panel.addEventListener("beforetoggle", toggle);
    return () => {
      panel.removeEventListener("beforetoggle", toggle);
      stop();
    };
  }, []);

  return (
    <span className="metricHelp">
      <button
        type="button"
        ref={button}
        aria-label={"Explain " + metric.name}
        aria-describedby={id}
        popoverTarget={id}
        onPointerEnter={(e) => {
          if (e.pointerType === "mouse") show();
        }}
        onPointerLeave={leave}
        onFocus={(e) => {
          if (e.target.matches(":focus-visible")) show();
        }}
        onKeyDown={(e) => {
          const panel = tip.current;
          if (
            panel.matches(":popover-open") &&
            panel.scrollHeight > panel.clientHeight &&
            (e.key === "ArrowDown" || e.key === "ArrowUp")
          ) {
            e.preventDefault();
            panel.scrollBy(0, e.key === "ArrowDown" ? 48 : -48);
          }
        }}
        onBlur={() => tip.current.hidePopover()}
        onClick={(e) => {
          e.preventDefault();
          if (pinned.current) tip.current.hidePopover();
          else {
            show();
            pinned.current = true;
          }
        }}
      >
        <Info size={17} aria-hidden="true" />
      </button>
      <span
        popover="auto"
        ref={tip}
        role="tooltip"
        id={id}
        className="metricTip"
        onPointerEnter={cancel}
        onPointerLeave={leave}
      >
        <span className="tipTitle">{metric.name}</span>
        <span>{metric.meaning}</span>
        <span className="tipFormula">
          <span className="tipHeading">Calculation</span>
          {metric.calculation}
        </span>
        {metric.rules.map(([label, origin, reason]) => (
          <span className="tipRule" key={label}>
            <span className="tipRow">
              <span className="tipHeading">{label}</span>
              <span className={"origin " + origin}>{origins[origin]}</span>
            </span>
            {reason}
          </span>
        ))}
        {readings && (
          <span className="tipReadings">
            {readings.map((value) => (
              <span key={value}>{value}</span>
            ))}
          </span>
        )}
      </span>
    </span>
  );
}
