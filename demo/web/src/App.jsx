import { useCallback, useEffect, useRef } from "react";
import DatasetContext, {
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
import useWorkbenchState from "./useWorkbenchState";
import useWorkspaceView from "./useWorkspaceView";
import { API_URL, EMPTY_LOCALIZATION } from "./workbenchConfig";

export default function App() {
  const onUploadedRef = useRef(null);
  const initialOfflineHandoffDone = useRef(false);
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

  const handleSelectDataset = useCallback(
    (id) => {
      initialOfflineHandoffDone.current = true;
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
