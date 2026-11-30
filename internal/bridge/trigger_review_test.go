package bridge

import (
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestSuiteReviewRequiresIndependentGainAndCorrectControls(t *testing.T) {
	b := testBridge(t)
	user := Principal{"owner"}
	cs := clientFor(t, b, user)
	store := func(name, expression string) toolVersion {
		t.Helper()
		args := Object{"name": name, "description": name, "input_schema": Object{"type": "object"}, "uses": []string{}, "script": "def run(args, ctx):\n    return {'action':'notify','data':{'value':" + expression + "}}"}
		out, err := cs.CallTool(t.Context(), &mcp.CallToolParams{Name: "bridge_save_tool", Arguments: args})
		if err != nil || out.IsError {
			t.Fatalf("save %s: %v %+v", name, err, out)
		}
		return toolVersion{"bridge.builtin/" + name, 1}
	}
	original := store("original", "min(args['value'], 1)")
	other := store("other", "args['value'] if args['value'] <= 1 else 0")
	control := store("control", "args['value']")
	sample := func(v int) replayCase {
		return replayCase{Arguments: Object{"value": v}, Expected: Object{"action": "notify", "data": Object{"value": v}}}
	}
	policy := &promotionPolicy{Mode: "manual", Metric: "reads", Holdout: []replayCase{sample(1)}, Blind: []replayCase{sample(8)}, Defects: []toolVersion{other}, Controls: []toolVersion{control}}
	f := Flow{Owner: user.Name, Handler: &original, Promotion: policy}
	check := func(proposal replayCase, observed Object, want string) {
		t.Helper()
		got, err := b.compareSuite(t.Context(), user, f, policy.Holdout, sample(2), proposal, observed, Object{})
		if err != nil || got != want {
			t.Fatalf("got %q, %v; want %q", got, err, want)
		}
	}
	check(sample(3), sample(2).Expected, "no verified gap")
	check(sample(8), sample(1).Expected, "no independent blind cases")
	check(sample(1), sample(1).Expected, "proposal did not reproduce a missed fault")
	check(sample(3), sample(1).Expected, "improved")
	policy.Controls = []toolVersion{other}
	check(sample(3), sample(1).Expected, "correct control failed")
	policy.Controls = []toolVersion{control}
	policy.Defects = []toolVersion{original}
	check(sample(3), sample(1).Expected, "no additional defect detected")
}
