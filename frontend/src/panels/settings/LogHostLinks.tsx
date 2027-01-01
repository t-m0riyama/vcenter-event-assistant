import { useEffect, useRef, useState, type RefObject } from 'react'

import { deleteLogHostLink, fetchLogHosts, saveLogHostLink } from '../../api/logHosts'
import type { LogHost, LogHostLink, LogHostList, VCenterLogHosts } from '../../api/schemas/logHosts'
import { ListState } from '../../components/ListState'
import { useTimeZone } from '../../datetime/useTimeZone'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useListLoad } from '../../hooks/useListLoad'
import {
  candidateText, changeErrorText, hostText, PAST_LOGS_NOTE, statusText, UNCHECKED_NOTE,
} from './logHostLinkText'
import './LogHostLinks.css'

const rowKey = (vcenter: VCenterLogHosts, row: LogHost) => `${vcenter.vcenter_id}/${row.host.toLowerCase()}`
const rowName = (vcenter: VCenterLogHosts, row: LogHost) => `${row.host}（${vcenter.vcenter_name}）`

/** 対応を付けられるか。重なる接続先と vCenter のログでは、対応を外すことしかできない。 */
const canLink = (vcenter: VCenterLogHosts, row: LogHost) =>
  vcenter.inventory_hosts.length > 0 && !row.ambiguous && row.link_status !== 'vcenter_log'

/** 結ぶホストを選ぶ欄。開いている 1 行だけに描く（表記とホストが多いと、選択肢の数が掛け算で増えるため）。 */
function LinkEditor({ vcenter, row, disabled, onSubmit, onClose }: {
  vcenter: VCenterLogHosts
  row: LogHost
  disabled: boolean
  onSubmit: (moid: string) => void
  onClose: () => void
}) {
  const [selected, setSelected] = useState('')
  const select = useRef<HTMLSelectElement>(null)
  useEffect(() => { select.current?.focus() }, [])
  const candidateMoids = new Set(row.candidates.map((host) => host.host_moid))
  const others = vcenter.inventory_hosts.filter((host) => !candidateMoids.has(host.host_moid))
  // 読み直しでインベントリから消えたホストは、選んでいないことにする。
  const moid = vcenter.inventory_hosts.some((host) => host.host_moid === selected) ? selected : ''
  return (
    <form
      className="log-host-links__editor"
      onSubmit={(event) => {
        event.preventDefault()
        if (moid && !disabled) onSubmit(moid)
      }}
    >
      <label>
        結ぶ ESXi ホスト
        <select ref={select} value={moid} onChange={(event) => setSelected(event.target.value)}>
          <option value="">ホストを選択</option>
          {row.candidates.length > 0 && (
            <optgroup label="候補">
              {row.candidates.map((host) => (
                <option key={host.host_moid} value={host.host_moid}>{candidateText(host)}</option>
              ))}
            </optgroup>
          )}
          <optgroup label="インベントリのホスト">
            {others.map((host) => <option key={host.host_moid} value={host.host_moid}>{hostText(host)}</option>)}
          </optgroup>
        </select>
      </label>
      <button type="submit" className="btn btn--filled" disabled={disabled || !moid}>内容を確かめる</button>
      <button type="button" className="btn btn--gray" onClick={onClose}>やめる</button>
    </form>
  )
}

/** ログのホストの表記（IP など）を、インベントリの ESXi ホストに結ぶ区画（Issue #569）。admin にだけ描く。 */
export function LogHostLinks({ generation, active = true, headingRef }: {
  /** 稼働中の収集の構成の世代。替わると、接続先が変わりうるので取り直す */
  readonly generation: number | null
  /** サブタブが表示中か。隠れたら確認を取りやめにする */
  readonly active?: boolean
  readonly headingRef: RefObject<HTMLHeadingElement | null>
}) {
  const { timeZone } = useTimeZone()
  const { confirm, dialog } = useConfirmDialog(active)
  const [data, setData] = useState<LogHostList | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ key: string; name: string; text: string; failed: boolean } | null>(null)
  const pending = useRef(false)
  const sectionRef = useRef<HTMLElement>(null)
  /** 操作した部品が消えたときに、フォーカスを戻す行。 */
  const returnTo = useRef<string | null>(null)

  const list = useListLoad(
    { key: `generation:${generation}`, fetch: fetchLogHosts },
    {
      onData: (fresh) => {
        setData(fresh)
        // 編集できなくなった行の欄は閉じる。残すと、次の読み直しで行が戻ったときに勝手に開き、フォーカスも移る。
        setEditing((key) => fresh.vcenters.some((vcenter) =>
          vcenter.hosts.some((row) => rowKey(vcenter, row) === key && canLink(vcenter, row))) ? key : null)
        // 成功の知らせは、読み直した一覧と食い違いうる。反映されたか分からない失敗の知らせは、確かめ終わるまで残す。
        setFeedback((current) => current?.failed ? current : null)
      },
      onClear: () => { setData(null); setEditing(null) },
    },
  )
  const { load } = list
  // 隠れている間に、インベントリの同期や収集の設定が進んでいることがある。
  useEffect(() => { if (active) void load({ background: true }) }, [active, load])

  useEffect(() => {
    if (busy || returnTo.current === null || editing === returnTo.current) return
    const key = returnTo.current
    returnTo.current = null
    // 利用者が別の場所へ移っていたら、奪わない。
    if (document.activeElement && document.activeElement !== document.body) return
    const row = [...sectionRef.current?.querySelectorAll<HTMLElement>('[data-log-host]') ?? []]
      .find((element) => element.dataset.logHost === key)
    const button = row?.querySelector<HTMLButtonElement>('button:not(:disabled)')
    ;(button ?? headingRef.current)?.focus()
  }, [busy, editing, data, headingRef])

  const change = async (vcenter: VCenterLogHosts, row: LogHost, work: () => Promise<void>, done: string) => {
    // disabled が描画に反映される前の、続けた送信も防ぐ。
    if (pending.current) return
    pending.current = true
    const key = rowKey(vcenter, row)
    returnTo.current = key
    setBusy(true)
    setFeedback(null)
    let result = { text: done, failed: false }
    try {
      await work()
    } catch (error) {
      result = { text: changeErrorText(error), failed: true }
    }
    // 失敗しても読み直す。ほかの操作で変わっていたり、応答が届かなくても反映されていたりするため。
    await load({ background: true, force: true })
    // ほかの行で選んでいる途中のホストは残す。
    setEditing((current) => current === key ? null : current)
    setFeedback({ key, name: rowName(vcenter, row), ...result })
    pending.current = false
    setBusy(false)
  }

  const unreadable = data && !data.settings_readable
    ? `${UNCHECKED_NOTE}${data.unreadable_collectors.length ? `読めない設定: ${data.unreadable_collectors.join('、')}` : ''}`
    : null

  const save = async (vcenter: VCenterLogHosts, row: LogHost, moid: string) => {
    const host = vcenter.inventory_hosts.find((item) => item.host_moid === moid)
    if (!host) return
    const label = row.link ? '付け替える' : '対応を付ける'
    const match = row.candidates.find((item) => item.host_moid === moid)?.match
    const ok = await confirm({
      title: row.link ? 'ログのホストの対応の付け替え' : 'ログのホストの対応',
      confirmLabel: label,
      message: (
        <>
          <dl className="log-host-links__summary">
            <dt>vCenter</dt><dd>{vcenter.vcenter_name}</dd>
            <dt>ログのホストの表記</dt><dd><bdi>{row.host}</bdi></dd>
            {row.link && <><dt>今のホスト</dt><dd>{hostText(row.link)}</dd></>}
            <dt>結ぶホスト</dt><dd><strong>{hostText(host)}</strong></dd>
          </dl>
          {match === 'short_name' && <p>短い名前だけが一致しています。同じホストのことかを確かめてください。</p>}
          {unreadable && <p>{unreadable}</p>}
          <p>この表記のログを、結ぶホストのログとして扱います。{PAST_LOGS_NOTE}</p>
        </>
      ),
    })
    if (!ok) return
    await change(
      vcenter, row,
      () => saveLogHostLink({ vcenter_id: vcenter.vcenter_id, host: row.host, host_moid: moid }, row.link),
      row.link ? '対応を付け替えました。' : '対応を付けました。',
    )
  }

  const remove = async (vcenter: VCenterLogHosts, row: LogHost, link: LogHostLink) => {
    const ok = await confirm({
      title: 'ログのホストの対応を外す',
      confirmLabel: '対応を外す',
      danger: true,
      message: (
        <>
          <p>「<bdi>{row.host}</bdi>」（{vcenter.vcenter_name}）と、{hostText(link)} の対応を外しますか？</p>
          <p>この表記のログは、ホスト名と同じ表記のときだけ、ホストで絞ったタイムラインに出るようになります。{PAST_LOGS_NOTE}ログは消えません。</p>
        </>
      ),
    })
    if (ok) await change(vcenter, row, () => deleteLogHostLink(link), '対応を外しました。')
  }

  const disabled = busy || list.status !== 'ready'
  const keys = new Set(data?.vcenters.flatMap((vcenter) => vcenter.hosts.map((row) => rowKey(vcenter, row))))

  const renderRow = (vcenter: VCenterLogHosts, row: LogHost) => {
    const key = rowKey(vcenter, row)
    const name = rowName(vcenter, row)
    const status = statusText(row, vcenter.inventory_synced)
    const linkable = canLink(vcenter, row)
    return (
      <li key={key} className="settings-list__item log-host-links__row" data-log-host={key}>
        <div className="settings-row__head">
          <bdi className="settings-row__title">{row.host}</bdi>
          <span className={`settings-row__badge${status.tone ? ` settings-row__badge--${status.tone}` : ''}`}>{status.label}</span>
        </div>
        {row.link && <p>結んだホスト: {hostText(row.link)}</p>}
        {status.text && <p className="log-host-links__note">{status.text}</p>}
        {linkable && (!row.link || status.tone) && row.candidates.length > 0 && (
          <p>候補: {row.candidates.map(candidateText).join(' ／ ')}</p>
        )}
        {feedback?.key === key && <p role={feedback.failed ? 'alert' : 'status'} className={feedback.failed ? 'error-banner' : undefined}>{feedback.text}</p>}
        {editing === key ? (
          <LinkEditor
            vcenter={vcenter} row={row} disabled={disabled}
            onSubmit={(moid) => void save(vcenter, row, moid)}
            onClose={() => { returnTo.current = key; setEditing(null) }}
          />
        ) : (
          <div className="settings-row__actions">
            {linkable && (
              <button
                type="button" className="btn btn--gray" disabled={disabled}
                aria-label={`${name}の${row.link ? '対応を付け替える' : '対応を付ける'}`}
                onClick={() => { setFeedback(null); setEditing(key) }}
              >
                {row.link ? '付け替える' : '対応を付ける'}
              </button>
            )}
            {row.link && (
              <button
                type="button" className="btn btn--danger" disabled={disabled} aria-label={`${name}の対応を外す`}
                onClick={() => row.link && void remove(vcenter, row, row.link)}
              >
                対応を外す
              </button>
            )}
          </div>
        )}
      </li>
    )
  }

  return (
    <section ref={sectionRef} className="log-host-links" aria-labelledby="log-host-links-title">
      <h2 id="log-host-links-title" ref={headingRef} tabIndex={-1}>ログのホストの対応</h2>
      <p className="hint">
        ログを集めた接続先の表記（IP・短い名前など）を、インベントリの ESXi ホストに結びます。
        結ぶと、ホストで絞ったタイムラインに、その表記のログも出ます。対応の無い表記は、ホスト名と同じときだけ出ます。
      </p>
      {unreadable && <p className="log-host-links__warning" role="note">{unreadable}</p>}
      {feedback && !keys.has(feedback.key) && <p role={feedback.failed ? 'alert' : 'status'}>{feedback.name}: {feedback.text}</p>}
      <button type="button" className="btn btn--gray" disabled={disabled} onClick={() => void load({ background: true, force: true })}>
        ログのホストの一覧を読み直す
      </button>
      <ListState
        list={list} noun="ログのホストの一覧" retryLabel="ログのホストの一覧を再試行" timeZone={timeZone}
        hasRows={Boolean(data?.vcenters.length)} empty="vCenter が登録されていません。"
      >
        {data?.vcenters.map((vcenter) => (
          <section key={vcenter.vcenter_id} aria-labelledby={`log-hosts-${vcenter.vcenter_id}`}>
            <h3 id={`log-hosts-${vcenter.vcenter_id}`}>{vcenter.vcenter_name}</h3>
            {vcenter.inventory_hosts.length === 0 && (
              <p className="log-host-links__warning">
                {vcenter.inventory_synced
                  ? 'インベントリに ESXi ホストが無いため、対応を付けられません。'
                  : 'インベントリがまだ同期されていないため、対応を付けられません。同期が終わってから、一覧を読み直してください。'}
              </p>
            )}
            {vcenter.hosts.length > 0
              ? <ul className="settings-list">{vcenter.hosts.map((row) => renderRow(vcenter, row))}</ul>
              : <p className="hint">対応を付けられる、ESXi のログのホストの表記がありません（vCenter のログには、対応を付けません）。</p>}
            {vcenter.hosts_total > vcenter.hosts.length && (
              <p className="hint">
                全 {vcenter.hosts_total} 件のうち {vcenter.hosts.length} 件を表示しています。過去のログにだけある表記のうち、
                {vcenter.hosts_total - vcenter.hosts.length} 件を省きました。
              </p>
            )}
          </section>
        ))}
      </ListState>
      {dialog}
    </section>
  )
}
