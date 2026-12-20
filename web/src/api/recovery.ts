export interface RecoveryPlan {
  plan_id: string;
  run_id: string;
  state: 'ready' | 'accepted' | 'waiting' | 'resumed' | 'blocked' | 'completed';
  action: 'retry' | 'resume' | 'handoff' | 'diagnose' | 'milestone' | 'takeover' | 'manual';
  can_execute: boolean;
  problem: string;
  preserved: string;
  next_step: string;
  authorization: string;
  paths: string[];
  evidence: string[];
  cost: string | null;
}
