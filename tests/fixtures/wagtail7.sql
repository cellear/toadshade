BEGIN TRANSACTION;
CREATE TABLE "auth_group" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "name" varchar(150) NOT NULL UNIQUE);
INSERT INTO "auth_group" VALUES(1,'Editors');
CREATE TABLE "auth_group_permissions" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "group_id" integer NOT NULL REFERENCES "auth_group" ("id"), "permission_id" integer NOT NULL REFERENCES "auth_permission" ("id"));
INSERT INTO "auth_group_permissions" VALUES(1,1,2);
CREATE TABLE "auth_permission" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "content_type_id" integer NOT NULL REFERENCES "django_content_type" ("id"), "codename" varchar(100) NOT NULL,
  "name" varchar(255) NOT NULL);
INSERT INTO "auth_permission" VALUES(1,1,'add_page','Can add page');
INSERT INTO "auth_permission" VALUES(2,6,'add_image','Can add image');
CREATE TABLE "auth_user" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "password" varchar(128) NOT NULL,
  "last_login" datetime NULL, "is_superuser" bool NOT NULL, "username" varchar(150) NOT NULL UNIQUE,
  "first_name" varchar(150) NOT NULL, "last_name" varchar(150) NOT NULL, "email" varchar(254) NOT NULL,
  "is_staff" bool NOT NULL, "is_active" bool NOT NULL, "date_joined" datetime NOT NULL);
INSERT INTO "auth_user" VALUES(1,'pbkdf2_sha256$not-a-real-hash','2026-03-14 09:00:00',1,'ranger','Jo','Ranger','ranger@creek.example',1,1,'2026-03-14 09:00:00');
CREATE TABLE "auth_user_groups" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "user_id" integer NOT NULL REFERENCES "auth_user" ("id"), "group_id" integer NOT NULL REFERENCES "auth_group" ("id"));
INSERT INTO "auth_user_groups" VALUES(1,1,1);
CREATE TABLE "django_content_type" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "app_label" varchar(100) NOT NULL, "model" varchar(100) NOT NULL);
INSERT INTO "django_content_type" VALUES(1,'wagtailcore','page');
INSERT INTO "django_content_type" VALUES(2,'notes','homepage');
INSERT INTO "django_content_type" VALUES(3,'notes','sectionpage');
INSERT INTO "django_content_type" VALUES(4,'notes','articlepage');
INSERT INTO "django_content_type" VALUES(5,'notes','plainpage');
INSERT INTO "django_content_type" VALUES(6,'wagtailimages','image');
CREATE TABLE "notes_articlepage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED,
  "date" date NOT NULL, "summary" text NOT NULL, "featured" bool NOT NULL, "cover_alt" varchar(250) NOT NULL,
  "body" text NOT NULL CHECK ((JSON_VALID("body") OR "body" IS NULL)),
  "cover_id" integer NULL REFERENCES "wagtailimages_image" ("id") DEFERRABLE INITIALLY DEFERRED);
INSERT INTO "notes_articlepage" VALUES(4,'2026-03-14','The first of many walks.',1,'Boardwalk over the creek at dawn','[{"id": "b1", "type": "paragraph", "value": "<p data-block-key=\"a1b2c\">The <strong>boardwalk</strong> starts at the lot. See <a linktype=\"page\" id=\"5\">about this site</a>, the <a linktype=\"document\" id=\"1\">trail guide</a> and <a href=\"https://example.org/creeks\">the county map</a>.</p><embed embedtype=\"image\" id=\"2\" format=\"left\" alt=\"Ferns beside the water\"/><h2 data-block-key=\"d3e4f\">Along the creek</h2><p data-block-key=\"g5h6i\">Mud, then gravel.</p>"}, {"id": "b2", "type": "code", "value": {"language": "bash", "code": "ls -la\r\necho done"}}, {"id": "b3", "type": "quote", "value": {"text": "Walk slowly.", "attribution": "A ranger"}}, {"id": "b4", "type": "image", "value": {"image": 2, "decorative": false, "alt_text": "Ferns, close up"}}, {"id": "b5", "type": "html", "value": "<iframe src=\"https://example.org/embed\"></iframe><p>Embedded map</p>"}, {"id": "b6", "type": "gallery", "value": [{"type": "item", "id": "b6a", "value": {"image": 1, "decorative": true, "alt_text": ""}}]}, {"id": "b7", "type": "heading", "value": "Plain heading text"}]',1);
INSERT INTO "notes_articlepage" VALUES(6,'2026-03-15','Live summary.',0,'','[{"id": "c1", "type": "paragraph", "value": "<p>Live body.</p>"}]',2);
INSERT INTO "notes_articlepage" VALUES(7,'2026-03-16','Unpublished.',0,'','[]',NULL);
CREATE TABLE "notes_homepage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED, "tagline" varchar(200) NOT NULL);
INSERT INTO "notes_homepage" VALUES(2,'Notes from a small creek');
CREATE TABLE "notes_plainpage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED, "cover_alt" varchar(250) NOT NULL,
  "body" text NOT NULL CHECK ((JSON_VALID("body") OR "body" IS NULL)),
  "cover_id" integer NULL REFERENCES "wagtailimages_image" ("id") DEFERRABLE INITIALLY DEFERRED);
INSERT INTO "notes_plainpage" VALUES(5,'','[{"id": "d1", "type": "paragraph", "value": "<p>A site about one creek.</p>\n<p>Nothing more.</p>"}]',3);
CREATE TABLE "notes_sectionpage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED, "blurb" varchar(200) NOT NULL);
INSERT INTO "notes_sectionpage" VALUES(3,'What happened at the creek.');
CREATE TABLE "taggit_tag" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "name" varchar(100) NOT NULL UNIQUE, "slug" varchar(100) NOT NULL UNIQUE);
INSERT INTO "taggit_tag" VALUES(1,'creek','creek');
CREATE TABLE "taggit_taggeditem" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "object_id" integer NOT NULL, "content_type_id" integer NOT NULL REFERENCES "django_content_type" ("id"),
  "tag_id" integer NOT NULL REFERENCES "taggit_tag" ("id"));
INSERT INTO "taggit_taggeditem" VALUES(1,1,6,1);
CREATE TABLE "wagtailcore_collection" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "path" varchar(255) NOT NULL UNIQUE, "depth" integer unsigned NOT NULL, "numchild" integer unsigned NOT NULL,
  "name" varchar(255) NOT NULL);
INSERT INTO "wagtailcore_collection" VALUES(1,'0001',1,0,'Root');
CREATE TABLE "wagtailcore_groupcollectionpermission" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "collection_id" integer NOT NULL REFERENCES "wagtailcore_collection" ("id"),
  "group_id" integer NOT NULL REFERENCES "auth_group" ("id"), "permission_id" integer NOT NULL REFERENCES "auth_permission" ("id"));
INSERT INTO "wagtailcore_groupcollectionpermission" VALUES(1,1,1,2);
CREATE TABLE "wagtailcore_grouppagepermission" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "group_id" integer NOT NULL REFERENCES "auth_group" ("id"), "page_id" integer NOT NULL REFERENCES "wagtailcore_page" ("id"),
  "permission_id" integer NULL REFERENCES "auth_permission" ("id"));
INSERT INTO "wagtailcore_grouppagepermission" VALUES(1,1,1,1);
CREATE TABLE "wagtailcore_locale" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "language_code" varchar(100) NOT NULL UNIQUE);
INSERT INTO "wagtailcore_locale" VALUES(1,'en');
CREATE TABLE "wagtailcore_page" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "path" varchar(255) NOT NULL UNIQUE, "depth" integer unsigned NOT NULL, "numchild" integer unsigned NOT NULL,
  "title" varchar(255) NOT NULL, "slug" varchar(255) NOT NULL, "live" bool NOT NULL,
  "has_unpublished_changes" bool NOT NULL, "url_path" text NOT NULL, "seo_title" varchar(255) NOT NULL,
  "show_in_menus" bool NOT NULL, "search_description" text NOT NULL, "go_live_at" datetime NULL,
  "expire_at" datetime NULL, "expired" bool NOT NULL,
  "content_type_id" integer NOT NULL REFERENCES "django_content_type" ("id") DEFERRABLE INITIALLY DEFERRED,
  "owner_id" integer NULL, "locked" bool NOT NULL, "latest_revision_created_at" datetime NULL,
  "first_published_at" datetime NULL,
  "live_revision_id" integer NULL REFERENCES "wagtailcore_revision" ("id") DEFERRABLE INITIALLY DEFERRED,
  "last_published_at" datetime NULL, "draft_title" varchar(255) NOT NULL, "locked_at" datetime NULL,
  "locked_by_id" integer NULL,
  "locale_id" integer NOT NULL REFERENCES "wagtailcore_locale" ("id") DEFERRABLE INITIALLY DEFERRED,
  "translation_key" char(32) NOT NULL,
  "alias_of_id" integer NULL REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED,
  "latest_revision_id" integer NULL REFERENCES "wagtailcore_revision" ("id") DEFERRABLE INITIALLY DEFERRED);
INSERT INTO "wagtailcore_page" VALUES(1,'0001',1,1,'Root','root',1,0,'/','',0,'',NULL,NULL,0,1,NULL,0,'2026-03-14 09:00:00','2026-03-14 09:00:00',NULL,'2026-03-14 09:00:00','Root',NULL,NULL,1,'00000000000000000000000000000001',NULL,NULL);
INSERT INTO "wagtailcore_page" VALUES(2,'00010001',2,2,'Creek Field Notes','home',1,0,'/home/','',0,'',NULL,NULL,0,2,NULL,0,'2026-03-14 09:00:00','2026-03-14 09:00:00',5,'2026-03-14 09:00:00','Creek Field Notes',NULL,NULL,1,'00000000000000000000000000000002',NULL,5);
INSERT INTO "wagtailcore_page" VALUES(3,'000100010001',3,3,'Notes','notes',1,0,'/home/notes/','',1,'',NULL,NULL,0,3,NULL,0,'2026-03-14 09:00:00','2026-03-14 09:00:00',NULL,'2026-03-14 09:00:00','Notes',NULL,NULL,1,'00000000000000000000000000000003',NULL,NULL);
INSERT INTO "wagtailcore_page" VALUES(4,'0001000100010001',4,0,'First walk','first-walk',1,0,'/home/notes/first-walk/','',0,'',NULL,NULL,0,4,NULL,0,'2026-03-14 09:00:00','2026-03-14 09:00:00',1,'2026-03-14 09:00:00','First walk',NULL,NULL,1,'00000000000000000000000000000004',NULL,1);
INSERT INTO "wagtailcore_page" VALUES(5,'000100010002',3,0,'About','about',1,0,'/home/about/','',1,'',NULL,NULL,0,5,NULL,0,'2026-03-14 09:00:00','2026-03-14 09:00:00',NULL,'2026-03-14 09:00:00','About',NULL,NULL,1,'00000000000000000000000000000005',NULL,NULL);
INSERT INTO "wagtailcore_page" VALUES(6,'0001000100010002',4,0,'Second walk','second-walk',1,1,'/home/notes/second-walk/','',0,'',NULL,NULL,0,4,NULL,0,'2026-03-15 09:00:00','2026-03-14 09:00:00',2,'2026-03-15 09:00:00','Second walk',NULL,NULL,1,'00000000000000000000000000000006',NULL,3);
INSERT INTO "wagtailcore_page" VALUES(7,'0001000100010003',4,0,'Not yet','not-yet',0,1,'/home/notes/not-yet/','',0,'',NULL,NULL,0,4,NULL,0,'2026-03-14 09:00:00',NULL,NULL,NULL,'Not yet',NULL,NULL,1,'00000000000000000000000000000007',NULL,4);
CREATE TABLE "wagtailcore_revision" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "created_at" datetime NOT NULL, "approved_go_live_at" datetime NULL, "user_id" integer NULL,
  "content" text NOT NULL CHECK ((JSON_VALID("content") OR "content" IS NULL)),
  "object_id" varchar(255) NOT NULL, "content_type_id" integer NOT NULL, "base_content_type_id" integer NOT NULL,
  "object_str" text NOT NULL);
INSERT INTO "wagtailcore_revision" VALUES(1,'2026-03-14 09:00:00',NULL,NULL,'{"pk": 4, "title": "First walk", "live": true, "has_unpublished_changes": false, "path": "", "depth": 0, "numchild": 0, "url_path": "", "content_type": 4, "summary": "The first of many walks.", "body": "[{\"id\": \"b1\", \"type\": \"paragraph\", \"value\": \"<p data-block-key=\\\"a1b2c\\\">The <strong>boardwalk</strong> starts at the lot. See <a linktype=\\\"page\\\" id=\\\"5\\\">about this site</a>, the <a linktype=\\\"document\\\" id=\\\"1\\\">trail guide</a> and <a href=\\\"https://example.org/creeks\\\">the county map</a>.</p><embed embedtype=\\\"image\\\" id=\\\"2\\\" format=\\\"left\\\" alt=\\\"Ferns beside the water\\\"/><h2 data-block-key=\\\"d3e4f\\\">Along the creek</h2><p data-block-key=\\\"g5h6i\\\">Mud, then gravel.</p>\"}, {\"id\": \"b2\", \"type\": \"code\", \"value\": {\"language\": \"bash\", \"code\": \"ls -la\\r\\necho done\"}}, {\"id\": \"b3\", \"type\": \"quote\", \"value\": {\"text\": \"Walk slowly.\", \"attribution\": \"A ranger\"}}, {\"id\": \"b4\", \"type\": \"image\", \"value\": {\"image\": 2, \"decorative\": false, \"alt_text\": \"Ferns, close up\"}}, {\"id\": \"b5\", \"type\": \"html\", \"value\": \"<iframe src=\\\"https://example.org/embed\\\"></iframe><p>Embedded map</p>\"}, {\"id\": \"b6\", \"type\": \"gallery\", \"value\": [{\"type\": \"item\", \"id\": \"b6a\", \"value\": {\"image\": 1, \"decorative\": true, \"alt_text\": \"\"}}]}, {\"id\": \"b7\", \"type\": \"heading\", \"value\": \"Plain heading text\"}]"}','4',4,1,'First walk');
INSERT INTO "wagtailcore_revision" VALUES(2,'2026-03-14 09:00:00',NULL,NULL,'{"pk": 6, "title": "Second walk", "live": true, "has_unpublished_changes": false, "path": "", "depth": 0, "numchild": 0, "url_path": "", "content_type": 4, "summary": "Live summary.", "body": "[{\"id\": \"c1\", \"type\": \"paragraph\", \"value\": \"<p>Live body.</p>\"}]", "featured": false}','6',4,1,'Second walk');
INSERT INTO "wagtailcore_revision" VALUES(3,'2026-03-15 09:00:00',NULL,NULL,'{"pk": 6, "title": "Second walk", "live": true, "has_unpublished_changes": true, "path": "", "depth": 0, "numchild": 0, "url_path": "", "content_type": 4, "summary": "Draft summary.", "body": "[{\"id\": \"c1\", \"type\": \"paragraph\", \"value\": \"<p>Draft body, not yet published.</p>\"}]", "featured": true}','6',4,1,'Second walk');
INSERT INTO "wagtailcore_revision" VALUES(4,'2026-03-14 09:00:00',NULL,NULL,'{"pk": 7, "title": "Not yet", "live": true, "has_unpublished_changes": false, "path": "", "depth": 0, "numchild": 0, "url_path": "", "content_type": 4, "summary": "Unpublished.", "body": "[]"}','7',4,1,'Not yet');
INSERT INTO "wagtailcore_revision" VALUES(5,'2026-03-14 09:00:00',NULL,NULL,'{"pk": 2, "title": "Creek Field Notes", "live": true, "has_unpublished_changes": false, "path": "", "depth": 0, "numchild": 0, "url_path": "", "content_type": 2, "tagline": "Notes from a small creek"}','2',2,1,'Creek Field Notes');
CREATE TABLE "wagtailcore_site" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "hostname" varchar(255) NOT NULL, "port" integer NOT NULL, "is_default_site" bool NOT NULL,
  "root_page_id" integer NOT NULL REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED,
  "site_name" varchar(255) NOT NULL);
INSERT INTO "wagtailcore_site" VALUES(1,'creek.example',80,1,2,'Creek Field Notes');
CREATE TABLE "wagtaildocs_document" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "title" varchar(255) NOT NULL, "file" varchar(100) NOT NULL, "created_at" datetime NOT NULL,
  "uploaded_by_user_id" integer NULL, "collection_id" integer NOT NULL, "file_size" integer unsigned NULL,
  "file_hash" varchar(40) NOT NULL);
INSERT INTO "wagtaildocs_document" VALUES(1,'Trail guide','documents/trail-guide.txt','2026-03-14 09:00:00',NULL,1,12,'');
CREATE TABLE "wagtailimages_image" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "title" varchar(255) NOT NULL, "file" varchar(100) NOT NULL, "width" integer NOT NULL, "height" integer NOT NULL,
  "created_at" datetime NOT NULL, "focal_point_x" integer unsigned NULL, "focal_point_y" integer unsigned NULL,
  "focal_point_width" integer unsigned NULL, "focal_point_height" integer unsigned NULL,
  "uploaded_by_user_id" integer NULL, "file_size" integer unsigned NULL, "collection_id" integer NOT NULL,
  "file_hash" varchar(40) NOT NULL, "description" varchar(255) NOT NULL);
INSERT INTO "wagtailimages_image" VALUES(1,'Boardwalk at dawn','original_images/boardwalk.png',8,8,'2026-03-14 09:00:00',2,2,4,4,NULL,1021,1,'0000000000000000000000000000000000000000','Boardwalk over the creek');
INSERT INTO "wagtailimages_image" VALUES(2,'ferns','original_images/ferns.png',8,8,'2026-03-14 09:00:00',NULL,NULL,NULL,NULL,NULL,NULL,1,'','');
INSERT INTO "wagtailimages_image" VALUES(3,'Lost photo','original_images/missing.png',8,8,'2026-03-14 09:00:00',NULL,NULL,NULL,NULL,NULL,NULL,1,'','A photo whose file is gone');
INSERT INTO "wagtailimages_image" VALUES(4,'Spare photo','original_images/spare.png',8,8,'2026-03-14 09:00:00',NULL,NULL,NULL,NULL,NULL,1021,1,'0000000000000000000000000000000000000000','Uploaded, never placed on a page');
CREATE TABLE "wagtailimages_rendition" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "filter_spec" varchar(255) NOT NULL, "file" varchar(100) NOT NULL, "width" integer NOT NULL,
  "height" integer NOT NULL, "focal_point_key" varchar(16) NOT NULL,
  "image_id" integer NOT NULL REFERENCES "wagtailimages_image" ("id") DEFERRABLE INITIALLY DEFERRED);
INSERT INTO "wagtailimages_rendition" VALUES(1,'width-800','images/boardwalk.width-800.png',8,8,'',1);
INSERT INTO "wagtailimages_rendition" VALUES(2,'fill-200x200','images/boardwalk.fill-200x200.png',8,8,'',1);
CREATE TABLE "wagtailredirects_redirect" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "old_path" varchar(255) NOT NULL, "is_permanent" bool NOT NULL, "redirect_link" varchar(255) NOT NULL,
  "redirect_page_id" integer NULL REFERENCES "wagtailcore_page" ("id"), "site_id" integer NULL,
  "automatically_created" bool NOT NULL, "created_at" datetime NULL, "redirect_page_route_path" varchar(255) NOT NULL);
INSERT INTO "wagtailredirects_redirect" VALUES(1,'/old-walk',1,'',4,NULL,0,'2026-03-14 09:00:00','');
INSERT INTO "wagtailredirects_redirect" VALUES(2,'/map',0,'https://example.org/map',NULL,NULL,0,'2026-03-14 09:00:00','');
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('django_content_type',6);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_locale',1);
INSERT INTO "sqlite_sequence" VALUES('wagtailimages_image',4);
INSERT INTO "sqlite_sequence" VALUES('wagtailimages_rendition',2);
INSERT INTO "sqlite_sequence" VALUES('taggit_tag',1);
INSERT INTO "sqlite_sequence" VALUES('taggit_taggeditem',1);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_collection',1);
INSERT INTO "sqlite_sequence" VALUES('auth_user',1);
INSERT INTO "sqlite_sequence" VALUES('auth_group',1);
INSERT INTO "sqlite_sequence" VALUES('auth_user_groups',1);
INSERT INTO "sqlite_sequence" VALUES('auth_permission',2);
INSERT INTO "sqlite_sequence" VALUES('auth_group_permissions',1);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_grouppagepermission',1);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_groupcollectionpermission',1);
INSERT INTO "sqlite_sequence" VALUES('wagtaildocs_document',1);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_page',7);
INSERT INTO "sqlite_sequence" VALUES('wagtailredirects_redirect',2);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_site',1);
INSERT INTO "sqlite_sequence" VALUES('wagtailcore_revision',5);
COMMIT;
