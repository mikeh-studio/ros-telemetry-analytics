import { useCallback, useEffect, useRef, useState } from "react";
import DatasetContext, {
  WORKSPACE_VIEWS,
  capability,
  datasetSupportsView,
  bestSupportedView,
  AnalysisUnavailable,
} from "./DatasetContext";
import WorkbenchShell from "./WorkbenchShell";
import UploadRecordingDialog from "./UploadRecordingDialog";
import TelemetryView from "./TelemetryView";
import LocalizationInvestigation from "./LocalizationInvestigation";
import LocalizationOverview from "./LocalizationOverview";
import RecordingInvestigation from "./RecordingInvestigation";
import CorpusSearch from "./CorpusSearch";
import RecordingCompare from "./RecordingCompare";
import useWorkbenchState, {
  clearRecordingDeepLinkParams,
} from "./useWorkbenchState";
import useWorkspaceView from "./useWorkspaceView";
import { API_URL, EMPTY_LOCALIZATION, remember } from "./workbenchConfig";

function parseNonNegativeParam(raw) {
  if (raw == null || raw === "") return null;
  const num = Number(raw);
  return Number.isFinite(num) && num >= 0 ? num : null;
}

export default function App() {
  const onUploadedRef = useRef(null);
  const initialOfflineHandoffDone = useRef(false);
  const navTokenRef = useRef(0);
  const [navigationTarget, setNavigationTarget] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    const incidentId = params.get("incident") || null;
    const startS = parseNonNegativeParam(params.get("t"));
    const endS = parseNonNegativeParam(params.get("end"));
    const datasetId = params.get("dataset") || null;
    if (!incidentId && startS === null) return null;
    const token = ++navTokenRef.current;
    return {
      token,
      datasetId,
      analysisId: null,
      incidentId,
      startS,
      endS,
    };
  });
  const state = useWorkbenchState({
    onUploaded: () => onUploadedRef.current?.(),
  });
  const offlineLike = state.isOffline || state.isPublicDemo;
  const [activeView, setActiveView] = useWorkspaceView(
    offlineLike,
    state.readinessLoaded,
  );
  const handleTabSelect = useCallback(
    (next) => {
      initialOfflineHandoffDone.current = true;
      setActiveView(next);
    },
    [setActiveView],
  );
  onUploadedRef.current = () => {
    if (offlineLike) handleTabSelect("recordings");
  };
  const {
    tabAvailability,
    availableDatasets,
    selectedDataset,
    chooseDataset,
    catalogNotice,
    uploading,
    uploadDialog,
    setUploadError,
    datasetLocked,
    snapshot,
    selectedRunMatches,
    selectedDatasetId,
    localization,
    refreshEvidenceCatalog,
    readinessLoaded,
    datasetsLoaded,
    isOffline,
    isPublicDemo,
  } = state;
  const recordingCapability = capability(selectedDataset, "recordings");
  const localizationCapability = capability(selectedDataset, "localization");
  const hasLocalization = availableDatasets.some(
    (d) => capability(d, "localization") === "ready",
  );
  const showLocalization = !datasetsLoaded || hasLocalization;
  const readyRecordingCount = availableDatasets.filter((d) =>
    ["ready", "limited"].includes(capability(d, "recordings")),
  ).length;
  const showCorpus = !datasetsLoaded || readyRecordingCount >= 1;
  const showCompare = !datasetsLoaded || readyRecordingCount >= 2;
  const isWorkspaceView = WORKSPACE_VIEWS.has(activeView);

  const handleOpenRecordingTarget = useCallback(
    ({
      datasetId,
      analysisId = null,
      incidentId = null,
      startS = null,
      endS = null,
    }) => {
      if (!datasetId) return;
      initialOfflineHandoffDone.current = true;
      chooseDataset(datasetId);
      const token = ++navTokenRef.current;
      setNavigationTarget({
        token,
        datasetId,
        analysisId,
        incidentId,
        startS,
        endS,
      });
      setActiveView("recordings");
    },
    [chooseDataset, setActiveView],
  );

  const handleNavigationHandled = useCallback(
    (token) => {
      if (selectedDatasetId) remember("workbench.dataset", selectedDatasetId);
      clearRecordingDeepLinkParams();
      setNavigationTarget((current) =>
        current?.token === token ? null : current,
      );
    },
    [selectedDatasetId],
  );

  // On initial catalog resolution in offline mode, land on a supported view for the selected dataset.
  useEffect(() => {
    if (!readinessLoaded || !datasetsLoaded) return;
    if (!offlineLike || initialOfflineHandoffDone.current) return;
    if (
      recordingCapability === "loading" ||
      localizationCapability === "loading"
    ) {
      return;
    }
    initialOfflineHandoffDone.current = true;
    if (!datasetSupportsView(selectedDataset, activeView, true)) {
      const nextView = bestSupportedView(selectedDataset, true);
      if (nextView) setActiveView(nextView);
    }
  }, [
    readinessLoaded,
    datasetsLoaded,
    offlineLike,
    selectedDataset,
    recordingCapability,
    localizationCapability,
    activeView,
    setActiveView,
  ]);

  useEffect(() => {
    if (!readinessLoaded || !datasetsLoaded) return;
    if (
      isPublicDemo &&
      !hasLocalization &&
      activeView === "localization" &&
      datasetSupportsView(selectedDataset, "recordings", true)
    ) {
      setActiveView("recordings");
    }
  }, [
    readinessLoaded,
    datasetsLoaded,
    isPublicDemo,
    hasLocalization,
    activeView,
    selectedDataset,
    setActiveView,
  ]);

  useEffect(() => {
    if (!readinessLoaded || !datasetsLoaded) return;
    if (
      (activeView === "compare" && !showCompare) ||
      (activeView === "corpus" && !showCorpus)
    ) {
      setActiveView(
        bestSupportedView(selectedDataset, offlineLike) || "recordings",
      );
    }
  }, [
    readinessLoaded,
    datasetsLoaded,
    activeView,
    showCompare,
    showCorpus,
    selectedDataset,
    offlineLike,
    setActiveView,
  ]);

  const handleSelectDataset = useCallback(
    (id) => {
      initialOfflineHandoffDone.current = true;
      setNavigationTarget(null);
      chooseDataset(id);
      const nextDataset = availableDatasets.find((d) => d.dataset_id === id);
      if (
        nextDataset &&
        !datasetSupportsView(nextDataset, activeView, offlineLike)
      ) {
        const nextView = bestSupportedView(nextDataset, offlineLike);
        if (nextView) setActiveView(nextView);
      }
    },
    [availableDatasets, activeView, offlineLike, chooseDataset, setActiveView],
  );

  return (
    <WorkbenchShell
      activeView={activeView}
      setActiveView={handleTabSelect}
      tabAvailability={tabAvailability}
      offlineMode={isOffline}
      publicDemo={isPublicDemo}
      hasLocalization={showLocalization}
      showCorpus={showCorpus}
      showCompare={showCompare}
      dialog={
        isPublicDemo ? null : (
          <UploadRecordingDialog
            dialogRef={uploadDialog}
            uploading={uploading}
            error={state.uploadError}
            onUpload={state.uploadDataset}
            offlineMode={isOffline}
          />
        )
      }
    >
      {!isWorkspaceView && (
        <DatasetContext
          datasets={availableDatasets}
          selected={selectedDataset}
          onSelect={handleSelectDataset}
          notice={catalogNotice}
          readOnly={isPublicDemo}
          action={
            isPublicDemo ? null : (
              <button
                className="header-upload"
                disabled={uploading}
                onClick={() => {
                  setUploadError("");
                  if (uploadDialog.current && !uploadDialog.current.open)
                    uploadDialog.current.showModal();
                }}
              >
                {uploading ? "Uploading…" : "Upload recording"}
              </button>
            )
          }
          onRefresh={() => refreshEvidenceCatalog()}
        />
      )}

      {datasetLocked && (
        <aside className="active-run-banner" role="status">
          Replay {snapshot.run?.payload?.status} on{" "}
          {snapshot.dataset_name || snapshot.dataset_id}.
          {!selectedRunMatches && (
            <>
              <span> Finish this replay before starting another.</span>
              <button
                onClick={() => {
                  chooseDataset(snapshot.dataset_id);
                  handleTabSelect("health");
                }}
              >
                Return to active replay
              </button>
            </>
          )}
        </aside>
      )}

      {!offlineLike && (
        <TelemetryView
          state={state}
          activeView={activeView}
          setActiveView={handleTabSelect}
        />
      )}
      {(!isPublicDemo || showLocalization) && (
        <section
          id="panel-localization"
          role="tabpanel"
          aria-labelledby="view-localization"
          hidden={activeView !== "localization"}
        >
          {localizationCapability !== "ready" ? (
            <AnalysisUnavailable
              dataset={selectedDataset}
              view="localization"
              onSwitchView={handleTabSelect}
              offlineMode={offlineLike}
            />
          ) : (
            <LocalizationInvestigation
              key={selectedDatasetId}
              standalone
              active={activeView === "localization"}
              evaluation={
                localization.dataset_id === selectedDatasetId
                  ? localization
                  : {
                      ...EMPTY_LOCALIZATION,
                      detail:
                        localization.detail || "Loading selected evaluation…",
                    }
              }
              apiUrl={API_URL}
              overview={
                <LocalizationOverview
                  points={
                    localization.dataset_id === selectedDatasetId
                      ? localization.trajectory || []
                      : []
                  }
                />
              }
            />
          )}
        </section>
      )}
      <section
        id="panel-recordings"
        role="tabpanel"
        aria-labelledby="view-recordings"
        hidden={activeView !== "recordings"}
      >
        {["ready", "limited", "stale", "not_analyzed"].includes(
          recordingCapability,
        ) ? (
          <RecordingInvestigation
            key={selectedDatasetId}
            datasetId={selectedDatasetId}
            apiUrl={API_URL}
            active={activeView === "recordings"}
            recordingStatus={recordingCapability}
            onEvidenceRebuilt={refreshEvidenceCatalog}
            readOnly={!readinessLoaded || isPublicDemo}
            navigationTarget={
              navigationTarget &&
              (!navigationTarget.datasetId ||
                navigationTarget.datasetId === selectedDatasetId)
                ? navigationTarget
                : null
            }
            onNavigationHandled={handleNavigationHandled}
          />
        ) : (
          <AnalysisUnavailable
            dataset={selectedDataset}
            view="recordings"
            onSwitchView={handleTabSelect}
            offlineMode={offlineLike}
          />
        )}
      </section>
      {(showCorpus || activeView === "corpus") && (
        <section
          id="panel-corpus"
          role="tabpanel"
          aria-labelledby="view-corpus"
          hidden={activeView !== "corpus"}
        >
          <CorpusSearch
            apiUrl={API_URL}
            active={activeView === "corpus"}
            onOpenRecording={handleOpenRecordingTarget}
          />
        </section>
      )}
      {(showCompare || activeView === "compare") && (
        <section
          id="panel-compare"
          role="tabpanel"
          aria-labelledby="view-compare"
          hidden={activeView !== "compare"}
        >
          <RecordingCompare
            apiUrl={API_URL}
            datasets={availableDatasets}
            datasetsLoaded={datasetsLoaded}
            active={activeView === "compare"}
            onOpenRecording={handleOpenRecordingTarget}
          />
        </section>
      )}
    </WorkbenchShell>
  );
}
