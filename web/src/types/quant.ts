export type CapabilityState = 'available' | 'configured' | 'unavailable' | 'degraded' | 'data_dependent';
export type QuantMarket = 'US' | 'CN';

export interface QuantCapabilities {
  status: CapabilityState;
  market: QuantMarket;
  pythonVersion: string;
  dailyPriceSemantics: 'forward_adjusted';
  markets: Record<string, CapabilityState>;
  qlib: { status: CapabilityState; version: string; execution: string; reason: string | null };
  models: { status: CapabilityState; required: Record<string, 'production' | 'unavailable'> };
  warnings: string[];
}

export interface QuantUniverseMember {
  code: string;
  name: string | null;
  effectiveFrom: string | null;
  effectiveTo: string | null;
}
export interface QuantUniverse {
  id: number;
  key: string;
  name: string;
  market: QuantMarket;
  benchmarkCode: string | null;
  config: Record<string, unknown>;
  memberCount: number;
  members: QuantUniverseMember[];
}
export interface QuantModelDefinition {
  id: number;
  key: string;
  name: string;
  modelType: string;
  taskType: string;
  frequency: string;
  enabled: boolean;
  supportedMarkets: QuantMarket[];
  targetDefinition?: Record<string, unknown>;
}
export interface QuantDatasetSnapshot {
  id: number;
  datasetKey: string;
  market: QuantMarket;
  dateFrom: string;
  dateTo: string;
  featureVersion: string;
  artifactUri: string | null;
  rowCount: number;
  symbolCount: number;
  universeMemberCount: number;
  trainingEligibleCount: number | null;
  universeCoverageRatio: number | null;
  minimumUniverseCoverage: number;
  trainingUnavailableReason: string | null;
  trainable: boolean;
  status: 'pending' | 'building' | 'ready' | 'failed';
  validationResult: Record<string, unknown>;
  createdAt: string;
  finishedAt: string | null;
}
export interface DatasetBuildAccepted { taskId: string; status: string; market: QuantMarket; universe: string }
export interface ModelRunCreateAccepted { modelRunId: number; taskId: string; status: 'pending'; market: QuantMarket }
export interface QuantDeleteResult { id: number; deleted: boolean; artifactDeleted: boolean }
export interface ModelRunCreatePayload {
  market: QuantMarket;
  modelKey: 'cross_section_lgbm' | 'time_series_lgbm';
  modelVersion: string;
  datasetSnapshotId: number;
}
export interface MarketScoreComponent {
  key: string;
  label: string;
  group: string;
  groupLabel: string;
  rawValue: number;
  rawFormat: 'percent' | 'number';
  score: number;
  weight: number;
  contribution: number;
}
export interface MarketScoreGroup {
  key: string;
  label: string;
  weight: number;
  score: number;
  contribution: number;
  components: MarketScoreComponent[];
}
export interface MarketScoreBreakdown {
  version: string;
  score: number;
  weightTotal: number;
  groups: MarketScoreGroup[];
}
export interface MarketRegime {
  id: number;
  tradeDate: string;
  market: string;
  modelVersion: string;
  regime: 'risk_on'|'neutral'|'risk_off';
  marketScore: number;
  maxEquityExposure: number;
  features: Record<string, unknown>;
  reasons: string[];
  scoreBreakdown: MarketScoreBreakdown | null;
}
export interface QuantSignal { id: number; tradeDate: string; market: QuantMarket; code: string; name:string|null; modelVersion: string; finalScore: number; marketScore: number|null; timeSeriesScore: number|null; crossSectionScore: number|null; riskPenalty: number; rankTotal?: number | null; universeRank: number|null; predictedReturn: number|null; signal: string; reasons: string[]; scoreComponents: Record<string, unknown> }
export interface QuantSignalReturns { return3D: number|null; return5D: number|null; returnSince: number|null; returnAsOf: string|null }
export interface SignalRanking { releaseId?: number|null; tradeDate: string|null; market: QuantMarket; universe: string; modelVersion: string|null; marketRegime: string|null; maxEquityExposure: number|null; items: (QuantSignal & QuantSignalReturns)[] }
export interface ModelRun {
  id: number;
  modelKey: string;
  modelVersion: string;
  runType: string;
  market: string;
  status: string;
  progress: number;
  splitConfig?: Record<string, unknown>;
  featureConfig?: Record<string, unknown>;
  targetConfig?: Record<string, unknown>;
  metrics: Record<string, unknown>;
  warnings: string[];
  error: string | null;
  artifactUri: string | null;
  createdAt: string;
}
export interface PortfolioItem { id:number; code:string; name:string|null; rank:number; targetWeight:number; finalScore:number; predictedReturn:number|null; signal:string; reasons:string[]; constraints:Record<string,unknown> }
export interface Portfolio { rankTotal?: number | null; id:number; tradeDate:string; market:QuantMarket; universe:string; modelVersion:string; status:string; maxEquityExposure:number; targetEquityExposure:number; summary:Record<string,unknown>; warnings:string[]; generatedAt:string; items:PortfolioItem[] }

export interface QuantRelease { id: number; market: QuantMarket; crossSectionId: number; timeSeriesId: number; active: boolean; reason: string; createdAt: string }
export interface QuantStatus { market: QuantMarket; universe: string; universeName: string; memberCount: number; latestAttempt: { tradeDate: string; status: string; error: string|null }|null }
export interface TrainingExperiment { market: QuantMarket; dateFrom: string; dateTo: string; modelVersion: string }
export interface TrainingPreflight { sessions: number; effectiveFrom: string; labelCutoff: string; initialTrainEnd: string; memberCount: number; eligibleCount: number; coverage: number; warning: string }
