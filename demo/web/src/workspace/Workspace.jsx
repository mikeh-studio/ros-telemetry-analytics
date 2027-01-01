import {
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
  useCallback,
  createContext,
  useContext,
} from "react";
import {
  House,
  VideoCamera,
  NavigationArrow,
  SidebarSimple,
  MagnifyingGlass,
  Star,
  ArrowRight,
  CaretRight,
  CaretDown,
  Question,
  Camera,
  ClockCounterClockwise,
  X,
  List,
  LockSimple,
  ArrowDown,
  ArrowUp,
  Scan as ScanIcon,
  SlidersHorizontal,
  Command,
  ArrowLeft,
  FolderSimple,
  Pulse,
} from "@phosphor-icons/react";
import { CameraCase, GuideSummary, Localization } from "./Investigations";
import { MapView, Spark } from "./Plots";
import { useRecommendations } from "./evidence";
import { saved, remember } from "../workbenchConfig";
import "./workspace.css";

function catalogEntry(dataset) {
  const {
    dataset_id: id,
    capabilities: caps,
    mission_duration_ms,
    coverage = [],
    source,
  } = dataset;
  const type =
    caps?.localization === "ready"
      ? "Localization"
      : caps?.health === "ready" && caps.recordings === "unsupported"
        ? "Telemetry"
        : "Recording";
  const family =
    source === "user_upload"
      ? "Uploads"
      : source === "live_ros2"
        ? "Live ROS 2"
        : dataset.name.includes(" · ")
          ? dataset.name.split(" · ")[0]
          : "Other";
  const signals =
    (type === "Localization" && family === "TUHH" && "AMCL, ground truth") ||
    (family === "TUM VI" &&
      coverage.some((c) => c.domain === "image") &&
      "Stereo camera, IMU") ||
    (family === "TUM RGB-D" &&
      coverage.some((c) => c.domain === "image") &&
      "RGB-D, transforms") ||
    (family === "LILocBench" &&
      coverage.some((c) => c.domain === "laser_scan") &&
      "LiDAR, odometry") ||
    [
      ...new Set(
        coverage
          .map((r) => r.domain)
          .filter((domain) => domain && domain !== "unclassified"),
      ),
    ].join(", ") ||
    dataset.file_format ||
    "—";
  return {
    ...dataset,
    id,
    family,
    type,
    signals,
    duration_s: mission_duration_ms == null ? null : mission_duration_ms / 1000,
    name:
      type === "Localization" &&
      family === "TUHH" &&
      dataset.runs?.some((r) => r.run_id === "rec_20250821_104113")
        ? "TUHH · Warehouse"
        : dataset.name,
  };
}
function stamp(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  const centiseconds = Math.round(seconds * 100);
  return (
    Math.floor(centiseconds / 6000) +
    ":" +
    ((centiseconds % 6000) / 100).toFixed(2).padStart(5, "0")
  );
}
const found = (d, q) =>
  [d.name, d.question, d.signals, d.purpose, d.family, d.dataset?.name]
    .join(" ")
    .toLowerCase()
    .includes(q.trim().toLowerCase());
const Navigation = createContext(null);
function Link({ to, children, ...props }) {
  const go = useContext(Navigation);
  const url = new URL(window.location.href);
  url.searchParams.set("view", to);
  return (
    <a
      href={url.search}
      onClick={(e) => {
        if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
          e.preventDefault();
          go(to);
        }
      }}
      {...props}
    >
      {children}
    </a>
  );
}
function Icon({ d, size = 18 }) {
  const I =
    d.type === "Localization"
      ? NavigationArrow
      : d.family === "LILocBench"
        ? ScanIcon
        : d.family === "TUM VI"
          ? VideoCamera
          : Camera;
  return <I size={size} className="kind" />;
}
function Header({ compact, toggle, show, where, badge, menu, menuButton }) {
  return (
    <header>
      <div className="identity">
        <button
          ref={menuButton}
          aria-expanded={menu}
          aria-controls="workspace-nav"
          className="mobile"
          aria-label="Open navigation"
          onClick={toggle}
        >
          <List />
        </button>
        <Link to="home">
          <img src="./favicon.svg" alt="" />
          ROS WORKBENCH
        </Link>
        <button
          aria-label={compact ? "Expand sidebar" : "Collapse sidebar"}
          title="Toggle sidebar"
          className="desktop"
          onClick={toggle}
        >
          <SidebarSimple />
        </button>
      </div>
      <div className="crumb">
        <Link to="home">Workspace</Link>
        <CaretRight size={12} />
        <span>{where}</span>
      </div>
      <button
        className="find"
        onClick={() => show("search")}
        aria-label="Search workspace"
      >
        <MagnifyingGlass size={16} />
        <span>Search workspace</span>
        <kbd>
          <Command size={12} />K
        </kbd>
      </button>
      <div className="tools">
        <span className="mode" title={badge}>
          {badge === "Read-only demo" ? (
            <>
              <LockSimple size={15} />
              <span className="modeLong">Read-only demo</span>
              <span className="modeShort">Demo</span>
            </>
          ) : (
            badge
          )}
        </span>
        <button onClick={() => show("help")} aria-label="Workspace help">
          <Question size={21} />
        </button>
      </div>
    </header>
  );
}
function Sidebar({
  page,
  menu,
  closeMenu,
  group,
  faved,
  history,
  catalog,
  openItem,
  offline,
}) {
  const groups = [...new Set(catalog.map((d) => d.family))];
  const nav = (key, title, I, active, tail) => (
    <Link
      key={key}
      to={key}
      title={title}
      aria-label={title}
      aria-current={active ? "page" : undefined}
    >
      <I size={18} />
      <span>{title}</span>
      {tail}
    </Link>
  );
  return (
    <>
      {menu && (
        <button onClick={closeMenu} className="veil" aria-label="Close menu" />
      )}
      <nav
        id="workspace-nav"
        className={menu ? "open" : ""}
        aria-label="Workspace"
      >
        <div className="primary">
          {nav("home", "Home", House, page === "home")}
          {nav(
            "catalog",
            "Recordings",
            VideoCamera,
            page === "catalog" || page === "camera",
          )}
          {catalog.some((d) => d.type === "Localization") && (
            <button
              aria-current={page === "missed" ? "page" : undefined}
              title="Localization"
              aria-label="Localization"
              onClick={() =>
                openItem(catalog.find((d) => d.type === "Localization"))
              }
            >
              <NavigationArrow />
              <span>Localization</span>
            </button>
          )}
          {!offline && nav("health", "Telemetry", Pulse, false)}
          {nav(
            "favorites",
            "Favorites",
            Star,
            page === "favorites",
            faved.length ? <small>{faved.length}</small> : null,
          )}
        </div>
        {!!groups.length && (
          <div className="navgroup">
            <h4>Collections</h4>
            {groups.map((g) =>
              nav(
                "collection/" + g,
                g,
                FolderSimple,
                group === g,
                <small>{catalog.filter((d) => d.family === g).length}</small>,
              ),
            )}
          </div>
        )}
        {!!history.length && (
          <div className="navgroup recent">
            <h4>Recently opened</h4>
            {history.map((d) => (
              <button
                key={d.id}
                title={d.name}
                aria-label={d.name}
                onClick={() => openItem(d)}
              >
                <ClockCounterClockwise size={18} />
                <span>{d.name}</span>
              </button>
            ))}
          </div>
        )}
        <div className="bottom">
          {nav("recordings", "Recording tools", ArrowRight, false)}
        </div>
      </nav>
    </>
  );
}
function Preview({ data }) {
  const camera = data.cameras?.[0];
  const rows = camera ? camera.rows : data.replay;
  const index = camera ? camera.samples[1].index : data.focus;
  const row = rows[index];
  return (
    <div className="preview">
      <div className="thumb">
        {camera ? (
          camera.samples
            .slice(0, 2)
            .map((sample) => (
              <img
                key={sample.index}
                src={sample.src}
                alt={"Camera 0 at " + rows[sample.index][0].toFixed(3) + " s"}
              />
            ))
        ) : (
          <MapView event={data} index={index} mini />
        )}
      </div>
      <div className="previewSignal">
        <div className="signalValue">
          {camera ? "Mean intensity" : "Position error"}
          <b>{camera ? row[1].toFixed(2) : row[5].toFixed(3) + " m"}</b>
        </div>
        <div className="spark">
          <Spark
            rows={rows}
            field={camera ? 1 : 5}
            color={camera ? "#63c4bd" : "#f3c064"}
            index={index}
          />
        </div>
        <div className="axis">
          <span>{rows[0][0].toFixed(2)} s</span>
          <span>{row[0].toFixed(3)} s</span>
          <span>{rows.at(-1)[0].toFixed(2)} s</span>
        </div>
      </div>
    </div>
  );
}
function Recommendations({ featured }) {
  return (
    <section className="recs">
      <h1>Guided investigations</h1>
      <div className="featured">
        {featured.map(({ id, name, dataset, data }) => {
          const title = (
            <div className="caseText">
              <strong>{name}</strong>
              <span>{dataset.name}</span>
            </div>
          );
          return data ? (
            <Link
              className="recommendation"
              key={id}
              to={id}
              aria-label={"Open " + name}
            >
              {title}
              <ArrowRight size={21} />
              <Preview data={data} />
            </Link>
          ) : (
            <div
              className="recommendation"
              key={id}
              role="status"
              aria-label={"Loading " + name}
            >
              {title}
              <div className="preview skeleton" />
            </div>
          );
        })}
      </div>
    </section>
  );
}
function Pin({ d, faved, pin }) {
  let selected = faved.includes(d.id);
  return (
    <button
      className={"pin " + (selected ? "on" : "")}
      onClick={() => pin(d.id)}
      title={selected ? "Remove from favorites" : "Add to favorites"}
      aria-label={"Favorite " + d.name}
      aria-pressed={selected}
    >
      <Star weight={selected ? "fill" : "regular"} size={16} />
    </button>
  );
}
function Catalog({ page, group, faved, pin, catalog, openItem, featured }) {
  const [q, filter] = useState(""),
    [kind, select] = useState("All analyses"),
    [sort, order] = useState(["", 1]);
  const fav = page === "favorites",
    homePage = page === "home",
    recordings = page === "catalog";
  const list = catalog.filter(
    (d) =>
      (!recordings || d.type === "Recording") &&
      (!fav || faved.includes(d.id)) &&
      (!group || d.family === group),
  );
  const data = list.filter(
    (d) => found(d, q) && (kind === "All analyses" || kind === d.type),
  );
  if (sort[0])
    data.sort(
      (a, b) =>
        sort[1] *
        (sort[0] === "duration"
          ? a.duration_s - b.duration_s
          : a.name.localeCompare(b.name)),
    );
  function sortBy(k) {
    order([k, sort[0] === k ? -sort[1] : 1]);
  }
  const heading =
    group ||
    (fav ? "Favorites" : recordings ? "Recordings" : "Dataset catalog");
  return (
    <>
      {homePage && featured.length > 0 && (
        <Recommendations featured={featured} />
      )}
      <section className="catalog">
        <div className="bar">
          <h2>
            {heading}
            <span aria-live="polite">({data.length})</span>
          </h2>
          <label className="filter">
            <MagnifyingGlass size={16} />
            <input
              aria-label="Filter datasets"
              placeholder="Filter datasets"
              value={q}
              onChange={(e) => filter(e.target.value)}
            />
            {q && (
              <button aria-label="Clear filter" onClick={() => filter("")}>
                <X size={14} />
              </button>
            )}
          </label>
          {!recordings && !group && (
            <label className="dropdown">
              <SlidersHorizontal size={16} />
              <select
                value={kind}
                onChange={(e) => select(e.target.value)}
                aria-label="Analysis type"
              >
                {["All analyses", ...new Set(catalog.map((d) => d.type))].map(
                  (k) => (
                    <option key={k}>{k}</option>
                  ),
                )}
              </select>
              <CaretDown size={12} />
            </label>
          )}
        </div>
        <div className="table">
          <div className="tr th">
            <span />
            {["name", "duration"].map((k) => (
              <button
                key={k}
                onClick={() => sortBy(k)}
                aria-label={`Sort by ${k === "name" ? "dataset" : "duration"} ${sort[0] === k && sort[1] > 0 ? "descending" : "ascending"}`}
              >
                {k === "name" ? "Dataset" : "Duration"}
                {sort[0] !== k ? (
                  <CaretDown size={11} />
                ) : sort[1] > 0 ? (
                  <ArrowUp size={13} />
                ) : (
                  <ArrowDown size={13} />
                )}
              </button>
            ))}
            <span className="signal">Signals</span>
            <span className="type">Analysis</span>
            <span />
          </div>
          {data.map((d) => (
            <div className="tr entry" key={d.id}>
              <Pin {...{ d, faved, pin }} />
              <button className="name" onClick={() => openItem(d)}>
                <Icon d={d} />
                <span>{d.name}</span>
              </button>
              <span className="duration">{stamp(d.duration_s)}</span>
              <span className="signal">{d.signals}</span>
              <span className="type">{d.type}</span>
              <CaretRight className="caret" size={15} />
            </div>
          ))}
          {!data.length && (
            <div className="empty">
              {fav && !list.length ? (
                <>
                  <Star size={22} />
                  <h2>No favorites yet</h2>
                  <p>Star a dataset to keep it here.</p>
                  <Link to="home">Browse datasets</Link>
                </>
              ) : (
                <>
                  <p>No datasets match this filter.</p>
                  <button
                    onClick={() => {
                      filter("");
                      select("All analyses");
                    }}
                  >
                    Clear filters
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </section>
    </>
  );
}
function Dialog({ mode, close, featured, catalog, openItem, publicDemo }) {
  const ref = useRef(null);
  const [q, filter] = useState("");
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    dialog.querySelector("input")?.focus();
    return () => dialog.close();
  }, []);
  function cycleFocus(e) {
    if (e.key !== "Tab") return;
    const controls = e.currentTarget.querySelectorAll(
      "button:enabled, input, a[href]",
    );
    const first = controls[0],
      last = controls[controls.length - 1];
    if (e.target === (e.shiftKey ? first : last)) {
      e.preventDefault();
      (e.shiftKey ? last : first).focus();
    }
  }
  const sections = [
    ["Investigations", featured],
    ["Datasets", catalog],
  ].map(([title, items]) => [title, items.filter((d) => found(d, q))]);
  return (
    <dialog
      ref={ref}
      aria-labelledby="workspace-dialog-title"
      onKeyDown={cycleFocus}
      onCancel={close}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
    >
      <section>
        <div className="row">
          <h2 id="workspace-dialog-title">
            {mode === "help" ? "About this workspace" : "Search workspace"}
          </h2>
          <button aria-label="Close dialog" onClick={close}>
            <X />
          </button>
        </div>
        {mode === "help" ? (
          <>
            <p>
              {publicDemo
                ? "This read-only demo uses saved measurements from public robotics datasets. No live robot is connected."
                : "Use Recording tools to inspect a recording or upload one for analysis."}
            </p>
            <h3>Start with an investigation</h3>
            <p>
              Compare two camera streams or replay a missed localization event.
              Select a frame or scrub a signal to move the shared cursor.
            </p>
            <h3>Explore the catalog</h3>
            <p>
              Open a dataset to use all analysis tools. Favorites and recent
              items are stored in this browser.
            </p>
            <p>Press ⌘ K or Ctrl K to search. Press Esc to close.</p>
          </>
        ) : (
          <>
            <input
              className="searchBox"
              value={q}
              placeholder="Search by dataset, investigation or signal"
              aria-label="Search by name or signal"
              onChange={(e) => filter(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  const first = sections.flatMap((s) => s[1])[0];
                  if (first) {
                    openItem(first);
                    close();
                  }
                }
              }}
            />
            {sections.map(([title, items]) =>
              items.length ? (
                <div key={title}>
                  <h4>{title}</h4>
                  {items.map((d) => (
                    <button
                      className="result"
                      key={d.id}
                      onClick={() => {
                        openItem(d);
                        close();
                      }}
                    >
                      <Icon d={d.dataset || d} />
                      {d.name} {d.pending && <small>Loading…</small>}
                      <ArrowRight />
                    </button>
                  ))}
                </div>
              ) : null,
            )}
            {sections.every((s) => !s[1].length) && (
              <p>No results found. Try “camera” or “LiDAR”.</p>
            )}
          </>
        )}
      </section>
    </dialog>
  );
}

function readList(key) {
  try {
    const ids = JSON.parse(saved(key, "[]"));
    return Array.isArray(ids) ? ids.filter((id) => typeof id === "string") : [];
  } catch {
    return [];
  }
}
export default function Workspace({
  page,
  navigate,
  datasets,
  loaded,
  publicDemo,
  offline,
  notice,
  onRefresh,
  onOpen,
}) {
  const [compact, setCompact] = useState(
    () => saved("workbench.compact", "") === "true",
  );
  const [menu, open] = useState(false),
    [modal, show] = useState("");
  const [favorites, setFav] = useState(() => readList("workbench.favorites"));
  const [recent, setRecent] = useState(() => readList("workbench.recent"));
  const catalog = loaded
    ? datasets.filter((d) => d.catalog_visible !== false).map(catalogEntry)
    : [];
  // Keep the two featured datasets together at the top of the default catalog.
  const rank = (d) =>
    d.id === "tum_vi_room4_512"
      ? 0
      : d.type === "Localization"
        ? 1
        : d.family === "TUM RGB-D"
          ? 2
          : 3;
  catalog.sort((a, b) => rank(a) - rank(b));
  const { featured, searchable, pending } = useRecommendations(catalog);
  const group = page.startsWith("collection/") ? page.slice(11) : null;
  const feature = featured.find((f) => f.id === page);
  const other = featured.find((f) => f.id !== page);
  const where =
    group ||
    { home: "Home", favorites: "Favorites", missed: "Localization" }[page] ||
    "Recordings";
  const faved = favorites.filter((id) => catalog.some((d) => d.id === id));
  const history = recent
    .map((id) => [...featured, ...catalog].find((d) => d.id === id))
    .filter(Boolean);
  const main = useRef(null);
  const menuButton = useRef(null);
  const closeMenu = useCallback(() => {
    open(false);
    menuButton.current?.focus({ preventScroll: true });
  }, []);
  useEffect(() => {
    open(false);
    show("");
  }, [page]);
  function record(id) {
    const ids = [id, ...recent.filter((r) => r !== id)].slice(0, 3);
    setRecent(ids);
    remember("workbench.recent", JSON.stringify(ids));
  }
  function go(next) {
    open(false);
    show("");
    if (searchable.some((f) => f.id === next)) record(next);
    navigate(next);
    document.documentElement.scrollTop = 0;
    main.current?.focus({ preventScroll: true });
  }
  function openItem(d, caseId) {
    if (d.data || d.pending) return go(d.id);
    record(d.id);
    document.documentElement.scrollTop = 0;
    onOpen(d, caseId);
  }
  useEffect(() => {
    const key = (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        open(false);
        show("search");
      }
      if (e.key === "Escape" && menu) closeMenu();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [menu, closeMenu]);
  function pin(id) {
    const ids = favorites.includes(id)
      ? favorites.filter((v) => v !== id)
      : [...favorites, id];
    setFav(ids);
    remember("workbench.favorites", JSON.stringify(ids));
  }
  const badge = publicDemo
    ? "Read-only demo"
    : offline
      ? "Offline mode"
      : "Streaming";
  return (
    <Navigation.Provider value={go}>
      <div className={"workspace " + (compact ? "compact" : "")}>
        <Header
          {...{ compact, where, show, badge, menu, menuButton }}
          toggle={() => {
            if (window.matchMedia("(max-width:800px)").matches) open(!menu);
            else {
              remember("workbench.compact", String(!compact));
              setCompact(!compact);
            }
          }}
        />
        <Sidebar
          {...{
            page,
            menu,
            closeMenu,
            group,
            faved,
            history,
            catalog,
            openItem,
          }}
          offline={offline || publicDemo}
        />
        <main tabIndex="-1" ref={main}>
          {notice && (
            <div role="status" className="row">
              {notice}
              <button onClick={onRefresh}>Refresh catalog</button>
            </div>
          )}
          {!loaded ? (
            <p role="status">Loading workspace…</p>
          ) : feature ? (
            <div key={page}>
              <div className="caseLinks">
                <Link to="home" className="back">
                  <ArrowLeft />
                  Investigations
                </Link>
                {other && (
                  <Link className="next" to={other.id}>
                    {other.name}
                    <ArrowRight />
                  </Link>
                )}
              </div>
              <div className="titlebar">
                <div>
                  <h1>{feature.name}</h1>
                  <p>
                    {feature.dataset.name} ·{" "}
                    <GuideSummary data={feature.data} />
                  </p>
                </div>
                <button
                  className="full-analysis"
                  onClick={() =>
                    openItem(
                      feature.dataset,
                      feature.data.study?.id ?? feature.data.item?.case_id,
                    )
                  }
                >
                  {page === "camera"
                    ? "Open full recording"
                    : "All localization events"}
                  <ArrowRight />
                </button>
              </div>
              {page === "camera" ? (
                <CameraCase {...feature} />
              ) : (
                <Localization {...feature} />
              )}
            </div>
          ) : page === "camera" || page === "missed" ? (
            <div className="empty">
              <p role="status">
                {pending
                  ? "Loading investigation…"
                  : "The evidence for this investigation is unavailable."}
              </p>
              <Link to="home">Browse datasets</Link>
            </div>
          ) : (
            <Catalog
              key={page}
              {...{
                page,
                group,
                faved,
                pin,
                catalog,
                openItem,
                featured: searchable,
              }}
            />
          )}
        </main>
        {modal && (
          <Dialog
            key={modal}
            mode={modal}
            close={() => show("")}
            featured={searchable}
            {...{ catalog, openItem, publicDemo }}
          />
        )}
      </div>
    </Navigation.Provider>
  );
}
