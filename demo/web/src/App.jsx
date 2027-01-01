import { useCallback, useEffect, useRef, useState } from "react";
import DatasetContext, {
  capability,
  datasetSupportsView,
  bestSupportedView,
  AnalysisUnavailable,
} from "./DatasetContext";
import WorkbenchShell from "./WorkbenchShell";
import { startAnalytics } from "./analytics";
import UploadRecordingDialog from "./UploadRecordingDialog";
import TelemetryView from "./TelemetryView";
import LocalizationInvestigation from "./LocalizationInvestigation";
import LocalizationOverview from "./LocalizationOverview";
import RecordingInvestigation from "./RecordingInvestigation";
import useWorkbenchState from "./useWorkbenchState";
import useWorkspaceView, { isWorkspace } from "./useWorkspaceView";
import Workspace from "./workspace/Workspace";
import { API_URL, EMPTY_LOCALIZATION } from "./workbenchConfig";

export default function App() {
  const onUploadedRef = useRef(null);
  const [handoff, setHandoff] = useState(null);
  const initialOfflineHandoffDone = useRef(false);
  const state = useWorkbenchState({
    onUploaded: () => onUploadedRef.current?.(),
  });
  useEffect(() => {
    if (state.readiness.public_demo) startAnalytics();
  }, [state.readiness.public_demo]);
  const offlineLike = state.isOffline || state.isPublicDemo;
  const [activeView, setActiveView] = useWorkspaceView(
    offlineLike,
    state.readinessLoaded,
    state.isPublicDemo &&
      (!state.datasetsLoaded ||
        state.availableDatasets.filter((d) => d.catalog_visible !== false)
          .length > 1),
    {
      datasetId: state.selectedDatasetId,
      handoff,
      restoreAnalysis(id, previous) {
        if (
          !state.availableDatasets.some(
            (d) => d.dataset_id === id && d.catalog_visible !== false,
          )
        )
          return;
        if (state.selectedDatasetId !== id) state.chooseDataset(id);
        setHandoff(previous?.dataset === id ? previous : null);
      },
    },
  );
  const handleTabSelect = useCallback(
    (next) => {
      initialOfflineHandoffDone.current = true;
      setActiveView(next);
    },
    [setActiveView],
  );
  onUploadedRef.current = () => {
    setHandoff(null);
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
    if (
      !isWorkspace(activeView) &&
      !datasetSupportsView(selectedDataset, activeView, true)
    ) {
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

  const handleSelectDataset = useCallback(
    (id) => {
      initialOfflineHandoffDone.current = true;
      setHandoff(null);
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

  // Workspace shortcuts need a compatible selection after leaving an
  // evaluation. The full tool tabs still preserve the user's chosen dataset.
  const navigateWorkspace = (next) => {
    if (
      !isWorkspace(next) &&
      !datasetSupportsView(selectedDataset, next, offlineLike)
    ) {
      const candidates = availableDatasets.filter(
        (d) =>
          d.catalog_visible !== false &&
          datasetSupportsView(d, next, offlineLike),
      );
      const dataset =
        (next === "health" &&
          candidates.find((d) => d.dataset_id === snapshot.dataset_id)) ||
        candidates[0];
      if (dataset) {
        setHandoff(null);
        chooseDataset(dataset.dataset_id);
      }
    }
    handleTabSelect(next);
  };

  const browsing = isWorkspace(activeView);
  const target = handoff?.dataset === selectedDatasetId ? handoff : null;
  const openDataset = (dataset, caseId) => {
    // Reopening a guided investigation should select that case, even if
    // the same recording is already open at another incident.
    if (caseId != null || dataset.dataset_id !== selectedDatasetId) {
      setHandoff((previous) =>
        caseId == null
          ? null
          : {
              dataset: dataset.dataset_id,
              caseId,
              revision: (previous?.revision ?? 0) + 1,
            },
      );
    }
    if (dataset.dataset_id !== selectedDatasetId)
      chooseDataset(dataset.dataset_id);
    handleTabSelect(bestSupportedView(dataset, offlineLike) || "recordings");
  };

  return (
    <WorkbenchShell
      workspace={
        browsing && (
          <Workspace
            page={activeView}
            navigate={navigateWorkspace}
            datasets={availableDatasets}
            loaded={datasetsLoaded && readinessLoaded}
            publicDemo={isPublicDemo}
            offline={isOffline}
            notice={catalogNotice}
            onRefresh={refreshEvidenceCatalog}
            onOpen={openDataset}
          />
        )
      }
      activeView={activeView}
      setActiveView={handleTabSelect}
      tabAvailability={tabAvailability}
      offlineMode={isOffline}
      publicDemo={isPublicDemo}
      hasLocalization={showLocalization}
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

      {datasetLocked && (!state.viewingLive || activeView !== "health") && (
        <aside className="active-run-banner" role="status">
          {snapshot.source_format === "live_ros2"
            ? `ROS 2 session on ${snapshot.dataset_name || snapshot.dataset_id}.`
            : `Replay ${snapshot.run?.payload?.status} on ${snapshot.dataset_name || snapshot.dataset_id}.`}
          {!selectedRunMatches && (
            <>
              <span>
                {" "}
                {snapshot.source_format === "live_ros2"
                  ? "Disconnect the live session before starting a replay."
                  : "Finish this replay before starting another."}
              </span>
              <button
                onClick={() => {
                  chooseDataset(snapshot.dataset_id);
                  handleTabSelect("health");
                }}
              >
                {snapshot.source_format === "live_ros2"
                  ? "Return to live session"
                  : "Return to active replay"}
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
              key={JSON.stringify([selectedDatasetId, target?.revision])}
              initialCaseId={target?.caseId}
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
            key={JSON.stringify([selectedDatasetId, target?.revision])}
            initialCaseId={target?.caseId}
            datasetId={selectedDatasetId}
            apiUrl={API_URL}
            active={activeView === "recordings"}
            recordingStatus={recordingCapability}
            onEvidenceRebuilt={refreshEvidenceCatalog}
            readOnly={!readinessLoaded || isPublicDemo}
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
    </WorkbenchShell>
  );
}
