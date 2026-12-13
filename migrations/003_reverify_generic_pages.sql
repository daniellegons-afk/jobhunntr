-- Run once:  psql jobhuntr -f migrations/003_reverify_generic_pages.sql
-- Earlier, any page with enough text counted as read, even menus and cookie banners.
-- Re-check every posting whose "ok" came from a page that yielded no location or work type.
UPDATE posting SET verified = false, last_checked = NULL, check_notes = NULL
 WHERE verified = true AND checked_by = 'dryrun'
   AND verified_location IS NULL AND verified_work_type IS NULL;
