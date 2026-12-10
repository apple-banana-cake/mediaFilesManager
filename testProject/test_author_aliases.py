"""Cross-platform names and bounded X context, entirely synthetic."""
import test_support
import json
import tempfile
import unittest
from pathlib import Path
from src.db import Database
from src import settings
from src.config_io import export_config, import_config_merge
from src.web.source_context import normalize_source_context


class AuthorAliases(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='author_aliases_')
        self.db=Database(Path(self.tmp.name)/'library.db')
        self.mid=self.db.insert_media('fixture.png','media/fixture.png','fixture.png','image')

    def tearDown(self):
        self.db.close();self.tmp.cleanup()

    def profile(self,aid,aliases,**extra):
        return self.db.save_author_editor(dict(id=aid,name=self.db.get_author(aid)['name'],aliases=aliases,links=[],platforms=[],introduction='Main profile',**extra))

    def context(self):
        return dict(site='x',url='https://x.com/Nocturemy/status/2120910035756663021',comments=[dict(id='123456',parent_id='2120910035756663021',name='Reader',handle='reader',text='A thoughtful reply',likes=18)],captured_at='2026-11-13T00:00:00Z')

    def test_aliases_merge_relations_profiles_links_platforms_and_archive_refs(self):
        main=self.db.add_author('主作者')
        other=self.db.add_author('OtherPlatformName')
        self.db.set_author_profile(other,'Other profile',['X'],append=True)
        self.db.put_links('author',other,[dict(url='https://x.com/OtherPlatformName',alias='X主页')])
        self.db.put_avatar(other,b'synthetic avatar','image/png')
        self.db.add_authors_to_medias([self.mid],[main],auto=True)
        self.db.add_authors_to_medias([self.mid],[other])
        self.db.set_author_cover(other,self.mid)
        self.db.save_collection('Author collection',dict(author_id=other))
        self.db.prepare_archive(self.mid)
        self.profile(main,['OtherPlatformName'])
        self.assertIsNone(self.db.get_author(other))
        self.assertEqual(self.db.find_author('OTHERPLATFORMNAME')['id'],main)
        self.assertEqual(self.db.get_or_create_author('otherplatformname'),main)
        self.assertEqual(self.db.annotation_snapshot([self.mid])[self.mid]['authors'],[(main,0)])
        self.assertEqual(self.db.get_author(main)['introduction'],'Main profile')
        self.assertEqual(self.db.get_author_platforms(main)[0]['name'],'X')
        self.assertEqual(self.db.get_links('author',main)[0]['url'],'https://x.com/OtherPlatformName')
        self.assertEqual(self.db.avatar_data(main)['content'],b'synthetic avatar')
        self.assertEqual(json.loads(self.db.list_collections()[0]['spec'])['author_id'],main)
        self.assertEqual(self.db.list_archives()[0]['payload']['annotations']['authors'],[[main,0]])
        self.assertEqual(self.db.list_archives()[0]['payload']['author_covers'],[main])
        self.assertEqual(self.db.count_authors('OtherPlatform'),1)
        self.assertEqual(self.db.list_authors_with_cover(keyword='OtherPlatform')[0]['id'],main)

    def test_alias_import_reuses_author_without_replacing_curated_profile(self):
        main=self.db.add_author('Main')
        self.profile(main,['Straße'])
        self.db.save_editor([dict(id=self.mid,authors=[dict(name='STRASSE',links=[dict(url='https://x.com/fixture',alias='X')],platforms=['X'])])])
        self.assertEqual(self.db.get_author_ids_for_media(self.mid),{main})
        self.assertEqual(self.db.get_author(main)['introduction'],'Main profile')
        self.assertEqual(len(self.db.list_authors()),1)
        self.db.rename_author(main,'Renamed')
        self.assertEqual(self.db.find_author('RENAMED')['id'],main)
        self.assertEqual(self.db.find_author('Main')['id'],main)
        self.profile(main,[])
        self.assertIsNone(self.db.find_author('STRASSE'))
        self.assertEqual(self.db.get_author_ids_for_media(self.mid),{main})

    def test_failed_alias_edit_rolls_back_all_metadata(self):
        main=self.db.add_author('Main');other=self.db.add_author('Other')
        with self.assertRaises(ValueError):
            self.db.save_author_editor(dict(id=main,name='Renamed',aliases=['Other',' '],links=[],platforms=['New platform']))
        self.assertEqual(self.db.get_author(main)['name'],'Main')
        self.assertIsNotNone(self.db.get_author(other))
        self.assertEqual(self.db.get_author_platforms(main),[])
        self.assertEqual(self.db.author_aliases(main),[])

    def test_context_undo_archive_config_and_repeatable_migration(self):
        main=self.db.add_author('Main');self.profile(main,['Alternate'])
        context=normalize_source_context(self.context())
        before=self.db.annotation_snapshot([self.mid])
        self.db.save_editor([dict(id=self.mid,source_context=context)])
        after=self.db.annotation_snapshot([self.mid])
        self.db.restore_annotations(before)
        self.assertEqual(json.loads(self.db.get_media(self.mid)['source_context']),{})
        self.db.restore_annotations(after)
        self.assertEqual(json.loads(self.db.get_media(self.mid)['source_context']),context)
        package=Path(self.tmp.name)/'config.zip';export_config(self.db,package)
        target=Database(Path(self.tmp.name)/'other.db')
        try:
            import_config_merge(target,package)
            self.assertEqual(target.find_author('ALTERNATE')['name'],'Main')
            row=target.get_media_by_rel_path('media/fixture.png')
            self.assertEqual(json.loads(row['source_context']),context)
        finally:target.close()
        self.db.close();self.db=Database(Path(self.tmp.name)/'library.db')
        self.assertEqual(self.db.find_author('Alternate')['id'],main)

    def test_context_validation_and_old_floating_settings(self):
        context=self.context();context['comments']*=6
        with self.assertRaises(ValueError):normalize_source_context(context)
        context=self.context();context['comments'][0]['parent_id']='another'
        with self.assertRaises(ValueError):normalize_source_context(context)
        context=self.context();context['comments'][0]['likes']='18K'
        with self.assertRaises(ValueError):normalize_source_context(context)
        migrated=settings._normalize(dict(floating_actions=['show','capture']))
        self.assertNotIn('floating_actions',migrated)
        self.assertEqual(migrated['capture_shortcut'],'Shift+Alt+C')
        for invalid in ('Ctrl+Alt', 'Ctrl+K+L', 'Alt+Alt+C', None, []):
            with self.assertRaises(ValueError):settings.normalize_capture_shortcut(invalid)
            self.assertEqual(settings._normalize(dict(capture_shortcut=invalid))['capture_shortcut'],'Shift+Alt+C')
        self.assertNotIn('x_capture_comments',migrated)


if __name__=='__main__':unittest.main()
