package bridge

import "testing"

func TestToolDiscoveryWithBusinessContext(t *testing.T) {
	var hits []searchHit
	for _, name := range []string{"issue_comment", "issue_create", "issue_delete", "issue_get", "issue_list", "issue_update_status"} {
		id := "devboard/" + name
		hits = append(hits, searchHit{id, name, "", nil, Object{"tool_id": id}})
	}
	hits[0].aliases = []string{"添加评论"}
	for _, tc := range []struct{ query, first string }{
		{"CLOUDWALKER issue", "devboard/issue_get"},
		{"CLOUDWALKER-642", "devboard/issue_get"},
		{"查看 CLOUDWALKER-642 工单", "devboard/issue_get"},
		{"delete CLOUDWALKER-642", "devboard/issue_delete"},
		{"devboard issue list", "devboard/issue_list"},
		{"devboard/issue_create", "devboard/issue_create"},
		{"添加评论", "devboard/issue_comment"},
		{"unrelatedword", ""},
	} {
		items := searchPage("tools", hits, inputQuery{Query: tc.query})["tools"].([]Object)
		got := ""
		if len(items) > 0 {
			got = items[0]["tool_id"].(string)
		}
		if got != tc.first {
			t.Errorf("%q: got %q, want %q", tc.query, got, tc.first)
		}
	}
	first := searchPage("tools", hits, inputQuery{Query: "devboard"})
	second := searchPage("tools", hits, inputQuery{Query: "devboard", Offset: first["next_offset"].(int)})
	if first["next_offset"] != 5 || second["next_offset"] != 0 || len(second["tools"].([]Object)) != 1 {
		t.Fatal(first, second)
	}
}
