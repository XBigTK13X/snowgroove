import { C, useAppContext } from 'snowgroove'
import Snow from '@snowsuite/expo-snowui'

export default function DeviceDetailsPage(props) {
    const { apiClient, changeTargetPlayer, routes } = useAppContext()
    const { navPush, navPop, currentRoute } = C.useSnowContext(props)
    const [remotePlayer, setRemotePlayer] = C.React.useState(null)
    const [canKill, setCanKill] = C.React.useState(null)
    const [killed, setKilled] = C.React.useState(null)
    const [isAdmin, setIsAdmin] = C.React.useState(null)

    C.React.useEffect(() => {
        apiClient.getRemotePlayer(currentRoute?.routeParams?.remotePlayerId).then((response) => {
            setRemotePlayer(response.player)
            setCanKill(response.can_kill)
            setIsAdmin(response.is_admin)
        })
    }, [])


    if (!remotePlayer) {
        return <C.SnowLabel center>Loading device...</C.SnowLabel>
    }

    let musicQueue = null
    if (remotePlayer?.music_queue) {

    } else {
        musicQueue = (
            <C.SnowText center>The queue on this device is currently empty.</C.SnowText>
        )
    }

    let status = null
    if (remotePlayer?.is_online === false) {
        status = <C.SnowText center>This device is offline.</C.SnowText>
    } else if (remotePlayer?.is_playing === true) {
        status = <C.SnowText center>This device is playing.</C.SnowText>
    } else if (remotePlayer?.is_playing === false) {
        status = <C.SnowText center>This device is paused.</C.SnowText>
    } else {
        status = <C.SnowText center>This device is not being used.</C.SnowText>
    }

    let killTitle = killed === true ? 'Cleared and Stopped' : "Kill Session (Long Press)"

    return (
        <C.SnowView {...props}>
            <C.SnowText center>{remotePlayer.name}</C.SnowText>
            <C.SnowGrid>
                <C.SnowTextButton focusStart title="Target This Device" onPress={() => {
                    changeTargetPlayer(remotePlayer.id, remotePlayer.name).then(() => {
                        navPush({
                            path: routes.musicSessionDetails,
                            func: false
                        })
                    })
                }} />
                {canKill ? <C.SnowTextButton focusStart title={killTitle} onLongPress={() => {
                    apiClient.killRemotePlayer(currentRoute?.routeParams?.remotePlayerId).then(() => {
                        apiClient.getRemotePlayer(currentRoute?.routeParams?.remotePlayerId).then((response) => {
                            setRemotePlayer(response.player)
                            setCanKill(response.can_kill)
                            setKilled(true)
                        })
                    })
                }} /> : null}
                {isAdmin ? <C.SnowTextButton title="Delete Device (hold)" onLongPress={() => {
                    apiClient.deleteRemotePlayer(currentRoute?.routeParams?.remotePlayerId).then(() => {
                        navPop()
                    })
                }} /> : null}
            </C.SnowGrid>
            <C.SnowText center>{remotePlayer.device_make}</C.SnowText>
            {status}
            {musicQueue}
        </C.SnowView>
    )
}
