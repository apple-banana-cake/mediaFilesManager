"""Shared tag deletion and alias rules, using only disposable synthetic libraries."""
import test_support
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from src.db import Database
from src.config_io import export_config, import_config_merge


class TagAliases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tag_aliases_')
        self.db = Database(Path(self.tmp.name) / 'library.db')
        self.mid = self.media('first')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def media(self, name):
        return self.db.insert_media(name+'.png', 'media/'+name+'.png', name+'.png', 'image')

    def aliases(self, tid, names, items=None):
        self.db.save_editor(items or [dict(id=self.mid)], [dict(id=tid, aliases=names)])

    def test_promote_existing_alias_and_move_roll_back_on_category_conflict(self):
        old_group=self.db.get_or_create_category("原分类")
        new_group=self.db.get_or_create_category("目标分类")
        tag=self.db.save_web_tag("旧名",category_name="原分类",aliases=["新名","其它写法"])
        move=self.db.get_or_create_tag("同名标签",old_group)
        conflict=self.db.get_or_create_tag("同名标签",new_group)
        items=[dict(id=self.mid,tags=[tag])]
        changes=[dict(id=tag,name="新名",aliases=["旧名","其它写法"]),dict(id=move,category_name="目标分类")]
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.save_editor(items,changes)
        self.assertEqual(self.db.get_tag(tag)["name"],"旧名")
        self.assertEqual(self.db.get_tag(move)["category_id"],old_group)
        self.assertFalse(self.db.get_tag_ids_for_media(self.mid))
        self.db.delete_tag(conflict)
        self.db.save_editor(items,changes)
        self.assertEqual(self.db.get_tag(move)["category_id"],new_group)
        self.assertEqual(self.db.tag_editor_state(tag)["name"],"新名")
        self.assertEqual(set(self.db.tag_editor_state(tag)["aliases"]),{"旧名","其它写法"})
        self.assertEqual(self.db.get_or_create_tag("旧名"),tag)
        self.assertEqual(self.db.get_tag_ids_for_media(self.mid),{tag})

    def test_ai_tag_review_conflicts_are_atomic_and_never_expand_a_merge(self):
        a=self.db.get_or_create_tag("海鸥")
        b=self.db.get_or_create_tag("gull")
        extra=self.db.get_or_create_tag("海鸥",self.db.get_or_create_category("其它"))
        c=self.db.get_or_create_tag("Sky Blue")
        _,versions=self.db.tag_review_snapshot([a,b,c])
        ops=[dict(id=c,action="rename",name="sky_blue"),dict(id=a,action="merge",target_id=b)]
        with self.assertRaisesRegex(ValueError,"未确认"):
            self.db.apply_tag_review(ops,versions)
        self.assertIsNotNone(self.db.get_tag(extra))
        self.assertIsNotNone(self.db.get_tag(a))
        self.assertEqual(self.db.get_tag(c)["name"],"Sky Blue")
        self.db.delete_tag(extra)
        self.db.save_web_tag("新海鸥",a)
        with self.assertRaisesRegex(ValueError,"审核期间"):
            self.db.apply_tag_review(ops,versions)
        _,versions=self.db.tag_review_snapshot([a,b,c])
        mapping=self.db.apply_tag_review(ops+[dict(id=b,action='move',category='鸟类')],versions)
        self.assertEqual(mapping,{a:b})
        self.assertEqual(self.db.tag_editor_state(b)['category_name'],'鸟类')
        self.assertEqual(self.db.find_tag('Sky Blue',None)['id'],c)

    def test_reviewed_split_keeps_source_and_rolls_back_conflicting_parts(self):
        tid=self.db.get_or_create_tag("雨夜")
        self.db.add_tags_to_medias([self.mid],[tid])
        _,expected=self.db.tag_review_snapshot([tid])
        category=self.db.get_or_create_category("时间")
        conflict=self.db.get_or_create_tag("夜晚",category)
        split=dict(id=tid,action="split",parts=[dict(name="下雨",category="天气"),dict(name="夜晚",category="时间")])
        with self.assertRaisesRegex(ValueError,"已存在"):
            self.db.apply_tag_review([split],expected)
        self.assertNotIn("天气",[c["name"] for c in self.db.list_categories()])
        self.db.delete_tag(conflict)
        self.db.apply_tag_review([split],expected)
        self.assertEqual(self.db.get_tag_ids_for_media(self.mid),{tid})
        self.assertEqual(self.db.tag_editor_state(tid)["name"],"雨夜")
        self.assertEqual({t["name"] for t in self.db.list_tags()},{"雨夜","下雨","夜晚"})

    def test_plain_editor_rename_preserves_identity_and_frees_only_unreserved_names(self):
        tag=self.db.get_or_create_tag("旧标签")
        self.db.add_tags_to_medias([self.mid],[tag])
        other=self.media("other")
        self.db.save_editor([dict(id=other,tags=[dict(name="旧标签")])],[dict(id=tag,name="新标签")])
        self.assertEqual(self.db.get_tag_ids_for_media(self.mid),{tag})
        self.assertEqual(self.db.get_tag(tag)["name"],"新标签")
        replacement=self.db.find_tag("旧标签",None)["id"]
        self.assertNotEqual(tag,replacement)
        self.assertEqual(self.db.get_tag_ids_for_media(other),{replacement})
        self.aliases(tag,["别名"])
        with self.assertRaisesRegex(ValueError,"名称"):
            self.db.save_editor([dict(id=self.mid)],[dict(id=tag,name="新标题"),dict(id=replacement,name="别名")])
        self.assertEqual(self.db.get_tag(tag)["name"],"新标签")
        self.assertEqual(self.db.get_tag(replacement)["name"],"旧标签")
        self.db.save_editor([dict(id=self.mid)],[dict(id=tag,name="别名")])
        self.assertEqual(self.db.tag_editor_state(tag),dict(name="别名",aliases=["新标签"],category_name=""))

    def test_rename_with_staged_aliases_preserves_an_occupied_name(self):
        source=self.db.get_or_create_tag('雾灯')
        existing=self.db.get_or_create_tag('街灯',self.db.get_or_create_category('街景'))
        self.db.add_tags_to_medias([self.mid],[source,existing])
        before=self.db.annotation_snapshot([self.mid])
        change=dict(id=source,name='街灯',aliases=['薄雾灯光'])
        for save in (self.db.validate_editor_draft,self.db.save_editor):
            with self.assertRaisesRegex(ValueError,'名称'):
                save([dict(id=self.mid)], [change])
            self.assertEqual(self.db.annotation_snapshot([self.mid]),before)
            self.assertEqual(self.db.get_tag(source)['name'],'雾灯')
            self.assertEqual(self.db.get_tag(existing)['name'],'街灯')
        with self.assertRaisesRegex(ValueError,'名称'):
            self.db.save_web_tag('街灯',source,aliases=['薄雾灯光'])
        self.assertEqual(self.db.annotation_snapshot([self.mid]),before)
        self.assertEqual(self.db.get_tag(source)['name'],'雾灯')
        # Without a global alias rule, distinct categories may share a display name.
        self.db.save_editor([dict(id=self.mid)],[dict(id=source,name='街灯')])
        self.assertEqual(self.db.get_tag_ids_for_media(self.mid),{source,existing})
        self.assertEqual(self.db.get_tag(source)['name'],'街灯')

    def test_management_aliases_merge_relations_and_saved_references(self):
        category=self.db.get_or_create_category('作品')
        main=self.db.get_or_create_tag('Main',category)
        source=self.db.get_or_create_tag('Other')
        member=self.media('member')
        gid=self.db.create_group('group',[member])
        self.db.add_tags_to_medias([self.mid],[main],auto=True)
        self.db.add_tags_to_medias([self.mid,member],[source])
        self.db.save_collection('Saved',dict(tag_ids=[source],exclude_tag_ids=[source]))
        archive=self.db.prepare_archive(self.mid)
        tid,mapping=self.db.save_web_tag('Renamed',main,'New category',aliases=['Other','Another'],return_mapping=True)
        self.assertEqual((tid,mapping),(main,{source:main}))
        self.assertEqual(self.db.get_tag(main)['name'],'Renamed')
        self.assertEqual(self.db.annotation_snapshot([self.mid])[self.mid]['tags'],[(main,0)])
        self.assertEqual(self.db.get_tag_ids_for_media(gid),{main})
        spec=json.loads(self.db.list_collections()[0]['spec'])
        self.assertEqual(spec['tag_ids'],[main]);self.assertEqual(spec['exclude_tag_ids'],[main])
        self.assertEqual(self.db.list_archives()[0]['payload']['annotations']['tags'],[[main,0]])
        self.assertEqual(self.db.get_or_create_tag('ANOTHER'),main)
        self.db.save_web_tag('Renamed',main,'New category',aliases=[])
        self.assertIsNone(self.db._find_tag_alias('Another'))
        self.assertIsNone(self.db.get_tag(source))
        self.assertEqual(self.db.get_tag_ids_for_media(member),{main})

    def test_management_name_category_and_alias_changes_roll_back_together(self):
        from unittest.mock import patch
        main=self.db.get_or_create_tag('Main')
        other=self.db.get_or_create_tag('Other')
        with patch.object(self.db,'_remap_tag_references',side_effect=ValueError('synthetic failure')):
            with self.assertRaises(ValueError):
                self.db.save_web_tag('Renamed',main,'New category',aliases=['Other'])
        self.assertEqual(self.db.get_tag(main)['name'],'Main')
        self.assertIsNone(self.db.get_tag(main)['category_id'])
        self.assertIsNotNone(self.db.get_tag(other))
        self.assertEqual(self.db.list_categories(),[])
        self.assertEqual(self.db._tag_aliases(),{})
        for value in ('bad',[None],[' '],['x'*301],['x']*1001):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):self.db.save_web_tag('New',category_name='Not saved',aliases=value)
                self.assertIsNone(self.db.find_tag('New',None))
                self.assertEqual(self.db.list_categories(),[])

    def test_management_new_tag_merges_and_reusing_alias_keeps_existing_rules(self):
        source=self.db.get_or_create_tag('Other')
        self.db.add_tags_to_medias([self.mid],[source])
        main,mapping=self.db.save_web_tag('Main',category_name='作品',aliases=['Other'],return_mapping=True)
        self.assertEqual(mapping,{source:main})
        self.assertEqual(self.db.get_tag_ids_for_media(self.mid),{main})
        self.assertEqual(self.db.save_web_tag('Other',category_name='Ignored'),main)
        self.assertEqual(self.db.get_or_create_tag('OTHER'),main)
        self.assertNotIn('Ignored',[r['name'] for r in self.db.list_categories()])
        self.assertTrue(self.db.web_taxonomy()[0][0]['has_alias_rule'])

    def test_merge_across_categories_preserves_manual_flags_and_groups(self):
        main = self.db.get_or_create_tag('东方project', self.db.get_or_create_category('作品'))
        source = self.db.get_or_create_tag('touhouproject')
        other = self.db.get_or_create_tag('TOUHOUProject', self.db.get_or_create_category('网站'))
        member = self.media('member')
        gid = self.db.create_group('group', [member])
        self.db.add_tags_to_medias([self.mid], [main], auto=True)
        self.db.add_tags_to_medias([self.mid, member], [source])
        self.db.add_tags_to_medias([member], [other], auto=True)
        self.aliases(main, [' touhouproject ', 'TOUHOUProject'], [dict(id=self.mid, tags=[source, main])])
        self.assertIsNone(self.db.get_tag(source))
        self.assertIsNone(self.db.get_tag(other))
        self.assertEqual(self.db.annotation_snapshot([self.mid])[self.mid]['tags'], [(main, 0)])
        self.assertEqual(self.db.get_tag_ids_for_media(member), {main})
        self.assertEqual(self.db.annotation_snapshot([gid])[gid]['tags'], [(main, 1)])
        self.assertEqual(self.db.get_or_create_tag('TOUHOUproject', 99999), main)
        self.assertEqual(self.db.get_or_create_tag('东方project'), main)
        self.assertEqual(self.db.web_taxonomy()[0][0]['aliases'], ['touhouproject'])

    def test_transitive_aliases_and_unicode_casefold(self):
        a = self.db.get_or_create_tag('Main')
        b = self.db.get_or_create_tag('Straße')
        self.aliases(b, ['Other spelling'])
        self.aliases(a, ['STRASSE'])
        self.assertIsNone(self.db.get_tag(b))
        self.assertEqual(self.db.get_or_create_tag('OTHER SPELLING'), a)
        self.assertEqual(self.db.get_or_create_tag('straße'), a)

    def test_preflight_and_failed_save_leave_everything_unchanged(self):
        a = self.db.get_or_create_tag('Main')
        b = self.db.get_or_create_tag('Other')
        items = [dict(id=self.mid, tags=[b], notes='saved')]
        taxonomy = [dict(id=a, aliases=['Other'], category_name='New category')]
        self.db.validate_editor_draft(items, taxonomy)
        self.assertIsNotNone(self.db.get_tag(b))
        self.assertEqual(self.db._tag_aliases(), {})
        self.assertFalse(self.db.list_categories())
        with self.assertRaises(ValueError):
            self.db.save_editor([dict(id=self.mid, tags=[b], authors=[dict(name='')])], taxonomy)
        self.assertIsNotNone(self.db.get_tag(b))
        self.assertEqual(self.db._tag_aliases(), {})
        self.assertFalse(self.db.list_categories())
        with self.assertRaises(ValueError):
            self.db.validate_editor_draft(items, [dict(id=a, aliases=['Other']), dict(id=b, delete=True)])
        for bad in ('text', [None], [' '], ['x'*301], ['x']*1001):
            with self.assertRaises(ValueError):
                self.db.validate_editor_draft(items, [dict(id=a, aliases=bad)])
        self.assertIsNotNone(self.db.get_tag(b))

    def test_new_draft_tag_merges_existing_tags_and_reuses_alias_on_later_save(self):
        source = self.db.get_or_create_tag('Other')
        self.db.add_tags_to_medias([self.mid], [source])
        second = self.media('second')
        draft = dict(name='Main', category_name='作品', aliases=['Other'], merge_ids=[source])
        self.db.save_editor([dict(id=self.mid, tags=[draft]), dict(id=second, tags=[draft])])
        main = self.db.find_tag('Other', None)['id']
        self.assertEqual(self.db.get_tag(main)['name'], 'Main')
        self.assertEqual(self.db.get_tag_ids_for_media(second), {main})
        self.assertIsNone(self.db.get_tag(source))
        self.db.save_editor([dict(id=second, tags=[dict(name='other', category_name='Unused')])])
        self.assertEqual(self.db.get_tag_ids_for_media(second), {main})
        self.assertNotIn('Unused', [r['name'] for r in self.db.list_categories()])

    def test_delete_removes_shared_relations_and_rules_only_at_save(self):
        main = self.db.get_or_create_tag('Main')
        self.aliases(main, ['Other'])
        second = self.media('second')
        gid = self.db.create_group('group', [second])
        self.db.add_tags_to_medias([self.mid, second], [main])
        self.db.validate_editor_draft([dict(id=self.mid, tags=[])], [dict(id=main, delete=True)])
        self.assertEqual(self.db.get_tag_ids_for_media(gid), {main})
        with self.assertRaises(ValueError):
            self.db.save_editor([dict(id=self.mid, tags=[main])], [dict(id=main, delete=True)])
        self.db.save_editor([dict(id=self.mid, tags=[])], [dict(id=main, delete=True)])
        for mid in (self.mid, second, gid):
            self.assertEqual(self.db.get_tag_ids_for_media(mid), set())
            self.assertIsNotNone(self.db.get_media(mid))
        self.assertIsNone(self.db.find_tag('Other', None))

    def test_removing_alias_rule_does_not_split_merged_tag(self):
        main = self.db.get_or_create_tag('Main')
        other = self.db.get_or_create_tag('Other')
        self.db.add_tags_to_medias([self.mid], [other])
        self.aliases(main, ['Other'])
        self.aliases(main, [])
        self.assertEqual(self.db.get_tag_ids_for_media(self.mid), {main})
        self.assertNotEqual(self.db.get_or_create_tag('Other'), main)

    def test_collections_archives_reopen_and_category_delete_keep_references(self):
        main = self.db.get_or_create_tag('Main')
        other = self.db.get_or_create_tag('Other')
        self.db.add_tags_to_medias([self.mid], [other])
        self.db.save_collection('saved', dict(tag_ids=[other, main], exclude_tag_ids=[other]))
        self.db.prepare_archive(self.mid)
        self.aliases(main, ['Other'])
        spec = json.loads(self.db.list_collections()[0]['spec'])
        self.assertEqual(spec['tag_ids'], [main])
        self.assertEqual(spec['exclude_tag_ids'], [main])
        self.assertEqual(self.db.list_archives()[0]['payload']['annotations']['tags'], [[main, 0]])
        self.db.close()
        self.db = Database(Path(self.tmp.name) / 'library.db')
        self.assertEqual(self.db.find_tag('OTHER', None)['id'], main)
        cid = self.db.get_or_create_category('Category')
        local = self.db.get_or_create_tag('Duplicate')
        grouped = self.db.get_or_create_tag('Duplicate', cid)
        self.aliases(grouped, ['Synonym'])
        # The alias rule unifies same canonical names across categories too.
        self.assertIsNone(self.db.get_tag(local))
        self.db.delete_category(cid)
        self.assertEqual(self.db.find_tag('Synonym', None)['id'], grouped)

    def test_config_round_trip_and_old_schema_migration(self):
        main = self.db.get_or_create_tag('东方project')
        self.aliases(main, ['touhouproject'])
        target = Path(self.tmp.name) / 'config.zip'
        export_config(self.db, target)
        other = Database(Path(self.tmp.name) / 'other.db')
        try:
            import_config_merge(other, target)
            merged = other.find_tag('TOUHOUproject', None)
            self.assertEqual(merged['name'], '东方project')
            self.assertEqual(len(other.web_taxonomy()[0]), 1)
        finally:
            other.close()
        self.db.close()
        import sqlite3
        conn = sqlite3.connect(Path(self.tmp.name) / 'library.db')
        conn.execute('DROP TABLE tag_alias')
        conn.commit()
        conn.close()
        self.db = Database(Path(self.tmp.name) / 'library.db')
        self.assertEqual(self.db._tag_aliases(), {})
        self.assertIsNotNone(self.db.get_tag(main))

    def test_renaming_keeps_old_aliases_and_reserves_new_canonical_name(self):
        main = self.db.get_or_create_tag('Main')
        self.aliases(main, ['Other'])
        self.db.save_web_tag('Renamed', main, 'Category')
        self.assertEqual(self.db.get_or_create_tag('RENAMED'), main)
        self.assertEqual(self.db.get_or_create_tag('Other'), main)
        self.db.rename_tag(main, 'Again')
        self.assertEqual(self.db.get_or_create_tag('AGAIN'), main)
        self.db.get_or_create_tag('Existing')
        with self.assertRaises(ValueError):
            self.db.save_web_tag('Existing', main, 'Category')
        self.assertEqual(self.db.get_tag(main)['name'], 'Again')

    def test_config_merge_preserves_local_rule_on_conflict(self):
        main = self.db.get_or_create_tag('Incoming')
        self.aliases(main, ['Shared spelling', 'Incoming only'])
        target = Path(self.tmp.name) / 'conflict.zip'
        export_config(self.db, target)
        other = Database(Path(self.tmp.name) / 'local.db')
        try:
            local = other.get_or_create_tag('Local')
            mid = other.insert_media('local.png', 'media/local.png', 'local.png', 'image')
            other.save_editor([dict(id=mid)], [dict(id=local, aliases=['Shared spelling'])])
            import_config_merge(other, target)
            self.assertEqual(other.find_tag('SHARED SPELLING', None)['id'], local)
            self.assertEqual(other.find_tag('Incoming only', None)['name'], 'Incoming')
        finally:
            other.close()

    def test_repeated_draft_alias_is_processed_once_and_conflicts_roll_back(self):
        source = self.db.get_or_create_tag('Other')
        draft = dict(name='Main', aliases=['Other'])
        items = [dict(id=self.mid, tags=[draft]) for _ in range(10)]
        from unittest.mock import patch
        with patch.object(self.db, '_set_tag_aliases', wraps=self.db._set_tag_aliases) as apply:
            self.db.save_editor(items)
            self.assertEqual(apply.call_count, 1)
        self.assertIsNone(self.db.get_tag(source))
        with self.assertRaises(ValueError):
            self.db.save_editor([dict(id=self.mid, tags=[dict(name='New', aliases=['A']), dict(name='New', aliases=['B'])])])
        self.assertIsNone(self.db.find_tag('New', None))


if __name__ == '__main__':
    unittest.main()
