import type { FramingCalibration } from "@/lib/syncEngine";

export interface ReferenceSwingData {
  id: string;
  club_type: string;
  handedness: string;
  camera_angle: string;
  shot_type: string;
  title: string;
  reference_author: string;
  source_url: string;
  content_license: string;
  storage_key: string;
  thumbnail_url: string | null;
  verified_club: boolean;
  verified_camera_angle: boolean;
  analysis_status: string;
  reference_category: "professional_standard" | "community_reference" | "test_fixture";
  is_verified_standard: boolean;
  verification_notes: string;
  source_type: string;
  fps: number;
  duration_ms: number;
  sha256: string;
  event_timestamps: Record<string, number>;
  pose_artifact: Record<string, any>;
  calibration_params: FramingCalibration & {
    torso_length?: number;
    is_slow_motion?: boolean;
    source_start_ms?: number;
    source_end_ms?: number;
    source_sha256?: string;
  };
  is_default: boolean;
  notes: string;
  stream_url: string;
  media_processed?: boolean;
  pose_analyzed?: boolean;
  is_valid_clip?: boolean;
  events_reliable?: boolean;
  supports_realtime_sync?: boolean;
  supports_phase_sync?: boolean;
}

export interface ClubCatalogItem {
  club_type: string;
  status: "available" | "missing_reference";
  reference_count: number;
  default_reference?: ReferenceSwingData | null;
}

export interface PostureMetricItem {
  id: string;
  phase: string;
  phase_zh?: string;
  phase_label?: string;
  metric_name?: string;
  name?: string;
  user_value: number | null;
  user_value_display?: string;
  ref_value: number | null;
  ref_value_display?: string;
  delta?: number | null;
  delta_display?: string;
  diff?: number | null;
  unit: string;
  general_benchmark_range?: string;
  description?: string;
  evaluation_text?: string;
  confidence?: number;
  reliability?: "high" | "medium" | "low" | "unreliable";
  is_reliable?: boolean;
  is_comparable?: boolean;
  target_jump_ms?: number;
  target_ms?: number;
  status: "optimal" | "moderate_diff" | "significant_diff" | "insufficient_evidence" | "not_comparable" | "good" | "warning" | "needs_work" | "unknown";
}

export interface PriorityFixItem {
  phase?: string;
  metric_name?: string;
  focus_area?: string;
  diff_str?: string;
  delta?: string;
  reliability?: string;
  confidence?: number;
  advice?: string;
  summary?: string;
  drill_name?: string;
  drill_steps?: string[];
  drill?: {
    name: string;
    preparation: string;
    execution: string;
    checkpoint: string;
  };
  retest_target?: string;
  target?: string;
}

export interface QuantitativePostureReport {
  user_swing_id?: string;
  swing_id?: string;
  ref_swing_id?: string | null;
  ref_id?: string;
  ref_title?: string;
  club_type: string;
  overall_status?: string;
  is_offline_mode: boolean;
  overall_reliability: string;
  metrics: PostureMetricItem[];
  priority_fix?: PriorityFixItem;
  priority_fix_summary?: string | null;
  actionable_drill?: any;
  retest_metric_target?: string | null;
  camera_compatibility?: {
    user_camera?: string;
    ref_camera?: string;
    is_compatible?: boolean;
    reason?: string;
  };
  geometry_calibration?: {
    is_aspect_corrected?: boolean;
    user_resolution?: string;
    user_aspect_ratio?: number;
    ref_resolution?: string;
    ref_aspect_ratio?: number;
    coordinate_system?: string;
    disclaimer?: string;
  };
  disclaimer: string;
  truthfulness_notice?: string;
}
