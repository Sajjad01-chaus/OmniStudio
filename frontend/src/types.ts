export type Platform = 'facebook' | 'instagram';
export type JobState = 'queued' | 'scheduled' | 'processing' | 'published' | 'failed';
export type Decision = 'approved' | 'rejected';
export type Validation = 'passed' | 'blocked' | 'unchecked';

export interface Brief {
  business: string;
  details: string;
  topic: string;
  audience: string;
  tone: string;
  facts: string[];
}

export interface Content {
  caption: string;
  hashtags: string[];
  cta: string;
}

export interface MediaAttachment {
  id: string;
  post_id: string;
  filename: string;
  content_type: string;
  size_bytes: number;
}

export interface Revision {
  id: string;
  number: number;
  content: Content;
  validation_state: Validation;
  findings: string[];
  model: string | null;
  created_at: string;
  media: MediaAttachment | null;
}

export interface HistoryEntry {
  revision: number;
  event: { decision: Decision; actor: string; reason: string; created_at: string };
}

export interface Job {
  id: string;
  platform: Platform;
  state: JobState;
  requested_at: string | null;
  available_at: string;
  published_at: string | null;
  attempt_count: number;
  error_code: string | null;
}

export interface JobDetail extends Job {
  mock_reference: string | null;
  media: MediaAttachment | null;
  schedule_changes: { previous_at: string; scheduled_at: string; changed_at: string }[];
  attempts: {
    number: number;
    started_at: string;
    finished_at: string | null;
    outcome: string | null;
    error_code: string | null;
  }[];
}

export interface Post {
  id: string;
  brief: Brief;
  created_at: string;
  revision: Revision | null;
  decision: Decision | null;
  history: HistoryEntry[];
  jobs: Job[];
}

export interface Dashboard {
  total_posts: number;
  scheduled_posts: number;
  published_posts: number;
  failed_jobs: number;
  posts: { id: string; topic: string; business: string; decision: Decision | null; jobs: Job[] }[];
}

export interface DemoConfig {
  mock_failure_simulation: boolean;
  live_ai_configured: boolean;
  media_max_bytes: number;
  image_suggestions_configured: boolean;
}
