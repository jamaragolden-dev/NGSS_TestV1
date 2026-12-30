import { Fragment } from 'react';

import { useBestScoresBySongForActiveProfile } from '@/features/profiles/hooks/use-best-scores-by-song';
import { t } from '@/i18n';
import { Separator } from '@/shared/components/ui/separator';
import { Spinner } from '@/shared/components/ui/spinner';
import type { Song } from '@/types/Song';

import { songKey } from '../../song/song-key';
import type { SongItemProps, SongListActions } from '../types';
import { SongGridCard } from './song-grid-card';

type SongGridProps = {
  songs: Song[];
  pluginStartIndex: number | null;
  pluginLoading: boolean;
  getItemProps: (song: Song, index: number) => SongItemProps;
  actions: SongListActions;
};

export const SongGrid = ({
  songs,
  pluginStartIndex,
  pluginLoading,
  getItemProps,
  actions,
}: SongGridProps) => {
  const bestScores = useBestScoresBySongForActiveProfile();

  return (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,18rem),1fr))] gap-3 p-1">
      {songs.map((song, index) => (
        <Fragment key={songKey(song)}>
          {pluginStartIndex !== null && index === pluginStartIndex ? (
            <li className="col-span-full pt-2">
              <div className="mb-2 text-xs font-semibold text-muted-foreground">
                {t('library.songList.remoteResults')}
              </div>
              {index > 0 ? <Separator /> : null}
            </li>
          ) : null}
          <li>
            <SongGridCard
              {...getItemProps(song, index)}
              actions={actions}
              bestScore={bestScores.get(song.file_hash)}
            />
          </li>
        </Fragment>
      ))}
      {pluginLoading ? (
        <>
          {pluginStartIndex !== null ? (
            <li className="col-span-full pt-2">
              <div className="mb-2 text-xs font-semibold text-muted-foreground">
                {t('library.songList.remoteResults')}
              </div>
              {pluginStartIndex > 0 ? <Separator /> : null}
            </li>
          ) : null}
          <li className="col-span-full flex items-center gap-2 px-1 py-3 text-xs text-muted-foreground">
            <Spinner className="size-3.5" />
            {t('plugins.searching')}
          </li>
        </>
      ) : null}
    </ul>
  );
};
