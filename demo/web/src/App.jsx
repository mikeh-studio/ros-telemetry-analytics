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
  const [activeView, setActiveView] = useWorkspaceView(
    state.isOffline,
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
    if (state.isOffline) handleTabSelect("recordings");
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
    isOffline,
  } = state;
  const recordingCapability = capability(selectedDataset, "recordings");
  const localizationCapability = capability(selectedDataset, "localization");

  // On initial catalog resolution in offline mode, land on a supported view for the selected dataset.
  useEffect(() => {
    if (!isOffline || initialOfflineHandoffDone.current) return;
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
    isOffline,
    selectedDataset,
    recordingCapability,
    localizationCapability,
    activeView,
    setActiveView,
  ]);

  const handleSelectDataset = useCallback(
    (id) => {
      initialOfflineHandoffDone.current = true;
      chooseDataset(id);
      const nextDataset = availableDatasets.find((d) => d.dataset_id === id);
      if (
        nextDataset &&
        !datasetSupportsView(nextDataset, activeView, isOffline)
      ) {
        const nextView = bestSupportedView(nextDataset, isOffline);
        if (nextView) setActiveView(nextView);
      }
    },
    [availableDatasets, activeView, isOffline, chooseDataset, setActiveView],
  );

  return (
    <WorkbenchShell
      activeView={activeView}
      setActiveView={handleTabSelect}
      tabAvailability={tabAvailability}
      offlineMode={isOffline}
      dialog={
        <UploadRecordingDialog
          dialogRef={uploadDialog}
          uploading={uploading}
          error={state.uploadError}
          onUpload={state.uploadDataset}
          offlineMode={isOffline}
        />
      }
    >
      <DatasetContext
        datasets={availableDatasets}
        selected={selectedDataset}
        onSelect={handleSelectDataset}
        notice={catalogNotice}
        action={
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

      {!isOffline && (
        <TelemetryView
          state={state}
          activeView={activeView}
          setActiveView={handleTabSelect}
        />
      )}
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
            offlineMode={isOffline}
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
          />
        ) : (
          <AnalysisUnavailable
            dataset={selectedDataset}
            view="recordings"
            onSwitchView={handleTabSelect}
            offlineMode={isOffline}
          />
        )}
      </section>
    </WorkbenchShell>
  );
}
