"""Which application calls only read: a corpus of names, the annotations, and SQL; a change is never sent twice."""

import asyncio
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from classify import is_read_only  # noqa: E402
from core.tools import MCPServer  # noqa: E402

READS = """get_work_order get_schedule list_change_orders get_rate_table get_purchase_order list_schedule_activities
get_order_status search_orders get_install_log read_log list_open_tickets get_issue list_issues get_file read_file
search_files list_directory get_pull_request list_commits get_commit_status query_database search_code get_channel_history
list_events find_free_time get_page fetch_url get_object_info list_models get_element_properties describe_table
list_tables check_inventory view_drawing show_sheet count_rows lookup_part get_merge_request list_releases
get_build_logs get_run_status list_pending_approvals get_change_history get_sign_off_status read_range
email_list openproject_get_work_package jira_comment_list docs_file_read download_file getWorkOrder
get_terms_and_conditions calculate_load validate_model inspect_assembly preview_email""".split()

WRITES = """create_work_order update_schedule approve_change_order send_email delete_file move_file write_file
edit_document add_comment post_message create_issue close_ticket set_rate run_script execute_sql order_parts
schedule_inspection rate_vendor status_transition view_and_annotate find_or_create get_and_mark_read
search_and_replace inspect_and_repair check_and_fix status_toggle crm_log_status jira_comment_status
tracker_link_check docs_file_preview log_time comment_on_issue open_ticket link_records export_report
clock_in check_out sign_in upload_drawing generate_report render_view apply_changes submit_rfi
acknowledge_get_alerts sync_list_items refresh_view_data assign_task publish_page mark_complete annotate_view transition_issue frobnicate_widget""".split()


class Corpus(unittest.TestCase):
  def test_names(self):
    wrong = [n for n in READS if not is_read_only({"name": n})] + [n for n in WRITES if is_read_only({"name": n})]
    self.assertEqual([], wrong)

  def test_annotations_come_first(self):
    self.assertTrue(is_read_only({"name": "send_x", "annotations": {"readOnlyHint": True}}))
    self.assertFalse(is_read_only({"name": "get_x", "annotations": {"readOnlyHint": False}}))
    self.assertFalse(is_read_only({"name": "get_x", "annotations": {"destructiveHint": True}}))

  def test_a_sql_change_in_the_arguments_is_a_change(self):
    tool = {"name": "query_database"}
    for sql in ("DELETE FROM a", "  update a set b=1", "-- x\ndrop table a", "with t as (select 1) insert into a select * from t"):
      self.assertFalse(is_read_only(tool, {"query": sql}), sql)
    for sql in ("SELECT * FROM a", "with t as (select 1) select * from t", "doors on level 2"):
      self.assertTrue(is_read_only(tool, {"query": sql}), sql)


class Session:
  def time_left(self):
    return 600


class Retry(unittest.TestCase):
  def sent(self, tool, args):
    server = MCPServer.__new__(MCPServer)
    server.session, server.tools, calls = Session(), [tool], []

    async def call_tool(name, arguments):
      calls.append(name)
      raise RuntimeError("tools/call: HTTP 502: bad gateway")

    server.call_tool = call_tool
    with self.assertRaises(RuntimeError):
      asyncio.run(server.call(tool["name"], args))
    return len(calls)

  def test_a_read_is_sent_again_and_a_change_is_not(self):
    self.assertEqual(2, self.sent({"name": "get_work_order"}, {}))
    self.assertEqual(1, self.sent({"name": "create_work_order"}, {}))
    self.assertEqual(1, self.sent({"name": "query_database"}, {"query": "DELETE FROM a"}))
    self.assertEqual(2, self.sent({"name": "set_value", "annotations": {"idempotentHint": True}}, {}))


if __name__ == "__main__":
  unittest.main(verbosity=2)
