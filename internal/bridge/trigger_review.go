package bridge

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
)

func reviewView(instance string, candidate, config, samples int, result string) Object {
	details := Object{}
	if json.Unmarshal([]byte(result), &details) != nil {
		details = Object{"decision": result}
	}
	details["revision"] = candidate
	details["review_id"] = fmt.Sprintf("%s/%d/%d/%d", instance, config, candidate, samples)
	return details
}

type approvalInput struct {
	Trigger  string `json:"trigger_id"`
	Review   string `json:"review_id"`
	Decision string `json:"decision"`
}
type suiteInput struct {
	Trigger  string     `json:"trigger_id"`
	Run      string     `json:"run_id"`
	Revision int        `json:"trigger_revision"`
	Suite    int        `json:"suite_revision"`
	Expected Object     `json:"expected"`
	Proposal replayCase `json:"proposal"`
}

func (b *Bridge) reviewTools(v *view) {
	tool(v, "review_trigger_candidate", "Approve or reject a specific pending handler review as trigger owner. Read review_id with get_trigger.", func(ctx context.Context, in approvalInput) (any, error) { return b.approveReview(ctx, v.user, in) })
	tool(v, "review_trigger_suite", "Owner verification adapter: submit an independently checked run result and labeled proposed replay input for comparison against the frozen blind controls.", func(ctx context.Context, in suiteInput) (any, error) { return b.reviewSuite(ctx, v.user, in) })
}

func (b *Bridge) approveReview(ctx context.Context, p Principal, in approvalInput) (Object, error) {
	if in.Decision != "approve" && in.Decision != "reject" {
		return nil, invalid("expected approve or reject")
	}
	b.modify.Lock()
	defer b.modify.Unlock()
	var f Flow
	current, err := b.store.Get("flow", in.Trigger, &f)
	if err != nil || f.Owner != p.Name {
		return nil, invalid("trigger unavailable")
	}
	tx, err := b.store.DB.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	var result string
	var candidate, config, samples int
	err = tx.QueryRow("SELECT candidate,config,samples,result FROM trigger_reviews WHERE instance=? AND ?=instance||'/'||config||'/'||candidate||'/'||samples", f.Instance, in.Review).Scan(&candidate, &config, &samples, &result)
	if err != nil {
		return nil, invalid("review unavailable")
	}
	details := reviewView(f.Instance, candidate, config, samples, result)
	status := "approved"
	if in.Decision == "reject" {
		status = "rejected"
	}
	if details["decision"] == status {
		return details, nil
	}
	if details["decision"] != "pending_approval" || config != current || f.Disabled || f.Handler == nil || f.Promotion == nil || f.Promotion.Mode != "manual" {
		return nil, invalid("review stale or already decided")
	}
	var latest int
	if err = tx.QueryRow("SELECT revision FROM objects WHERE kind='binding' AND id=?", strings.TrimPrefix(f.Handler.ID, "bridge.builtin/")).Scan(&latest); err != nil || latest != candidate {
		return nil, invalid("candidate changed")
	}
	var newest int
	if err = tx.QueryRow("SELECT max(samples) FROM trigger_reviews WHERE instance=? AND candidate=? AND config=?", f.Instance, candidate, config).Scan(&newest); err != nil || newest != samples {
		return nil, invalid("review superseded")
	}
	if status == "approved" {
		f.Handler = &toolVersion{f.Handler.ID, candidate}
		if err = b.store.PutTx(tx, p.Name, "flow", f.ID, f, current); err != nil {
			return nil, err
		}
	}
	details["decision"] = status
	raw, _ := json.Marshal(details)
	if _, err = tx.Exec("UPDATE trigger_reviews SET result=? WHERE instance=? AND candidate=? AND config=? AND samples=?", string(raw), f.Instance, candidate, config, samples); err != nil {
		return nil, err
	}
	return details, tx.Commit()
}

func (b *Bridge) reviewSuite(ctx context.Context, p Principal, in suiteInput) (Object, error) {
	var f Flow
	config, err := b.store.Get("flow", in.Trigger, &f)
	if err != nil || f.Owner != p.Name {
		return nil, invalid("trigger unavailable")
	}
	var saved []byte
	err = b.store.DB.QueryRow("SELECT report FROM suite_reviews WHERE instance=? AND run=? AND suite=?", f.Instance, in.Run, in.Suite).Scan(&saved)
	if err == nil {
		var report Object
		err = json.Unmarshal(saved, &report)
		return report, err
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	policy := f.Promotion
	if f.Disabled || policy == nil || policy.Mode != "manual" || len(policy.Blind) == 0 || len(policy.Defects) == 0 || len(policy.Controls) == 0 || in.Revision != config || in.Suite != f.SuiteRevision || f.Handler == nil {
		return nil, invalid("stale revision or missing frozen suite")
	}
	var input, output []byte
	if err = b.store.DB.QueryRow("SELECT input,output FROM trigger_runs WHERE instance=? AND id=? AND status IN ('processed','skipped')", f.Instance, in.Run).Scan(&input, &output); err != nil {
		return nil, invalid("completed evidence required")
	}
	var run invocation
	var observed struct {
		Result Object
		Calls  []recordedRead
	}
	if err = b.store.Decode("run", in.Run, input, &run); err != nil {
		return nil, err
	}
	if err = b.store.Decode("out", in.Run, output, &observed); err != nil {
		return nil, err
	}
	if !run.Replay || run.Handler == nil || *run.Handler != *f.Handler || run.SuiteRevision != in.Suite {
		return nil, invalid("evidence version changed")
	}
	evidence := replayCase{run.Args, in.Expected, observed.Calls}
	base := append([]replayCase{}, policy.Holdout...)
	for _, c := range f.Learned {
		base = append(base, c)
	}
	report := Object{"run_id": in.Run, "suite_revision": in.Suite, "handler_revision": f.Handler.Revision, "decision": "retained"}
	decision, err := b.compareSuite(ctx, p, f, base, evidence, in.Proposal, observed.Result, report)
	if err != nil {
		return nil, err
	}
	report["reason"] = decision
	report["proposal_digest"] = replayDigest(in.Proposal)

	var archived []byte
	if decision == "improved" {
		if f.Learned == nil {
			f.Learned = map[string]replayCase{}
		}
		f.Learned[in.Run] = evidence
		f.Learned["proposal/"+in.Run] = in.Proposal
		f.SuiteRevision++
		archived, err = b.store.Seal("suite-review", f.Instance+"/"+in.Run, map[string]any{"handler": f.Handler, "policy": policy, "learned": f.Learned, "revision": f.SuiteRevision})
		if err != nil {
			return nil, err
		}
		report["decision"] = "promoted"
		report["active_suite_revision"] = f.SuiteRevision
	}
	b.modify.Lock()
	defer b.modify.Unlock()
	tx, err := b.store.DB.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	// Another worker may have completed the same evidence while we replayed it.
	err = tx.QueryRow("SELECT report FROM suite_reviews WHERE instance=? AND run=? AND suite=?", f.Instance, in.Run, in.Suite).Scan(&saved)
	if err == nil {
		var existing Object
		err = json.Unmarshal(saved, &existing)
		return existing, err
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	var current int
	if err = tx.QueryRow("SELECT revision FROM objects WHERE kind='flow' AND id=?", f.ID).Scan(&current); err != nil || current != config {
		return nil, invalid("trigger changed during review")
	}
	if decision == "improved" {
		if err = b.store.PutTx(tx, p.Name, "flow", f.ID, f, config); err != nil {
			return nil, err
		}
	}
	raw, _ := json.Marshal(report)
	if _, err = tx.Exec("INSERT INTO suite_reviews(instance,run,suite,report,snapshot) VALUES(?,?,?,?,?)", f.Instance, in.Run, in.Suite, raw, archived); err != nil {
		return nil, err
	}
	return report, tx.Commit()
}

func replayDigest(sample replayCase) string { raw, _ := json.Marshal(sample); return digest(raw) }

func (b *Bridge) compareSuite(ctx context.Context, p Principal, f Flow, base []replayCase, evidence, proposal replayCase, observed Object, report Object) (string, error) {
	policy := f.Promotion
	if proposal.Arguments == nil || proposal.Expected == nil || evidence.Expected == nil {
		return "", invalid("independently labeled evidence and proposal required")
	}
	if validReplayOutput(observed, evidence.Expected, policy.Fields) {
		return "no verified gap", nil
	}
	// Compare business input and recorded responses. Generated run IDs and timestamps
	// cannot turn a previously visible source snapshot into an independent blind case.
	key := func(s replayCase) string {
		args := caseKey(s.Arguments)
		if len(s.Calls) > 0 {
			calls := make([]string, 0, len(s.Calls))
			for _, call := range s.Calls {
				raw, _ := json.Marshal(call)
				calls = append(calls, string(raw))
			}
			sort.Strings(calls)
			raw, _ := json.Marshal(calls)
			return digest(raw)
		}
		return args
	}
	seen := map[string]bool{key(proposal): true, key(evidence): true}
	for _, c := range base {
		seen[key(c)] = true
	}
	var blind []replayCase
	for _, c := range policy.Blind {
		if !seen[key(c)] {
			blind = append(blind, c)
			seen[key(c)] = true
		}
	}
	if len(blind) == 0 {
		return "no independent blind cases", nil
	}
	passes := func(ref toolVersion, cases []replayCase) (bool, error) {
		if ref.Revision < 1 {
			return false, invalid("challenge revisions must be pinned")
		}
		def, _, err := b.readVersion(ref, p)
		if err != nil {
			return false, err
		}
		for _, c := range cases {
			_, ok, err := b.scoreCase(ctx, p, def, ref.Revision, c, policy)
			if ctx.Err() != nil {
				return false, ctx.Err()
			}
			if err != nil {
				return false, err
			}
			if !ok {
				return false, nil
			}
		}
		return true, nil
	}
	wasValid, err := passes(*f.Handler, base)
	if err != nil {
		return "", err
	}
	reproduced, err := passes(*f.Handler, []replayCase{evidence})
	if err != nil {
		return "", err
	}
	proposed, err := passes(*f.Handler, []replayCase{proposal})
	if err != nil {
		return "", err
	}
	if !wasValid || reproduced || proposed {
		return "proposal did not reproduce a missed fault", nil
	}
	caught := []string{}
	for _, ref := range policy.Defects {
		if ref == *f.Handler {
			continue
		}
		old, err := passes(ref, base)
		if err != nil {
			return "", err
		}
		hidden, err := passes(ref, blind)
		if err != nil {
			return "", err
		}
		next, err := passes(ref, []replayCase{proposal})
		if err != nil {
			return "", err
		}
		if old && !hidden && !next {
			caught = append(caught, fmt.Sprintf("%s@%d", ref.ID, ref.Revision))
		}
	}
	report["additional_defects"] = caught
	report["blind_cases"] = len(blind)
	for _, ref := range policy.Controls {
		ok, err := passes(ref, append(append(append([]replayCase{}, base...), evidence, proposal), blind...))
		if err != nil {
			return "", err
		}
		if !ok {
			return "correct control failed", nil
		}
	}
	report["correct_controls_passed"] = len(policy.Controls)
	if len(caught) == 0 {
		return "no additional defect detected", nil
	}
	return "improved", nil
}
