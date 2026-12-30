/*
 * Copyright 2025 Lawnchair Launcher
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package app.lawnchair.lawnicons.data.repository.iconrequest

import android.app.Application
import android.util.Log
import app.lawnchair.lawnicons.data.api.IconRequestSettingsAPI
import app.lawnchair.lawnicons.data.model.Component
import app.lawnchair.lawnicons.data.model.IconInfo
import app.lawnchair.lawnicons.data.model.IconRequestModel
import app.lawnchair.lawnicons.data.model.SystemIconInfo
import app.lawnchair.lawnicons.data.repository.AppFilter
import app.lawnchair.lawnicons.data.repository.IconDataSource
import app.lawnchair.lawnicons.data.repository.PreferenceManager
import dev.zacsweers.metro.AppScope
import dev.zacsweers.metro.ContributesBinding
import dev.zacsweers.metro.SingleIn
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

interface IconRequestRepository {
    val iconRequestList: StateFlow<IconRequestModel?>
    val isEnabled: StateFlow<Boolean>

    suspend fun refresh()
    suspend fun createIconRequestZip(
        currentIconRequests: List<SystemIconInfo>?,
        pointsMap: Map<Component, Int>? = null,
    ): File?
}

@SingleIn(AppScope::class)
@ContributesBinding(AppScope::class)
class IconRequestRepositoryImpl(
    @param:AppFilter val iconDataSource: IconDataSource,
    val application: Application,
    private val api: IconRequestSettingsAPI,
    private val preferenceManager: PreferenceManager,
) : IconRequestRepository {
    private val coroutineScope = CoroutineScope(Dispatchers.IO)

    private val _iconRequestList = MutableStateFlow<IconRequestModel?>(null)
    override val iconRequestList = _iconRequestList.asStateFlow()

    private val _isEnabled = MutableStateFlow(false)
    override val isEnabled = _isEnabled.asStateFlow()

    private var cachedRawIcons: Pair<List<IconInfo>, List<SystemIconInfo>>? = null
    private var cachedApiEnabled: Boolean = false

    val disableUnthemedFilter = preferenceManager.disableUnthemedFilter.asFlow()

    init {
        coroutineScope.launch {
            refresh()
        }
        coroutineScope.launch {
            disableUnthemedFilter.collect { disableUnthemedFilter ->
                cachedRawIcons?.let { rawIcons ->
                    updateIconRequestList(rawIcons.first, rawIcons.second, !disableUnthemedFilter)
                }
            }
        }
        coroutineScope.launch {
            preferenceManager.forceEnableIconRequest.asFlow().collect { forceEnabled ->
                _isEnabled.value = cachedApiEnabled || forceEnabled
            }
        }
    }

    override suspend fun refresh() {
        withContext(Dispatchers.IO) {
            val apiEnabled = try {
                api.getIconRequestSettings().enabled
            } catch (_: Exception) {
                false
            }
            cachedApiEnabled = apiEnabled

            val iconList = iconDataSource.getIconInfo()
                .sortedWith(compareBy(String.CASE_INSENSITIVE_ORDER) { it.label })
            val allSystemPackages = application.getSystemIconInfo(emptyList())
                .sortedWith(compareBy(String.CASE_INSENSITIVE_ORDER) { it.label })

            cachedRawIcons = Pair(iconList, allSystemPackages)

            val forceEnabled = preferenceManager.forceEnableIconRequest.get()
            _isEnabled.value = apiEnabled || forceEnabled

            val disableUnthemedFilter = preferenceManager.disableUnthemedFilter.get()
            updateIconRequestList(iconList, allSystemPackages, !disableUnthemedFilter)
        }
    }

    private suspend fun updateIconRequestList(
        lawniconsIconList: List<IconInfo>,
        systemPackageList: List<SystemIconInfo>,
        filterIcons: Boolean = true,
    ) = withContext(Dispatchers.Default) {
        val unthemedApps = if (filterIcons) {
            filterUnthemedApps(lawniconsIconList, systemPackageList)
        } else {
            systemPackageList
        }

        _iconRequestList.value = IconRequestModel(
            list = unthemedApps,
            iconCount = unthemedApps.size,
        )
    }

    override suspend fun createIconRequestZip(
        currentIconRequests: List<SystemIconInfo>?,
        pointsMap: Map<Component, Int>?,
    ): File? {
        if (currentIconRequests.isNullOrEmpty()) {
            Log.d("IconRequestRepo", "No icon requests to bundle.")
            return null
        }
        return IconRequestBundler.createIconRequestZip(application, currentIconRequests, pointsMap)
    }
}

/**
 * Filters system apps to find those without a themed icon.
 *
 * @param lawniconsIconList List of themed icons from Lawnicons
 * @param systemPackageList List of all system packages
 * @return A list of system packages that don't have a corresponding themed icon
 */
internal fun filterUnthemedApps(
    lawniconsIconList: List<IconInfo>,
    systemPackageList: List<SystemIconInfo>,
): List<SystemIconInfo> {
    val themedComponentStrings = lawniconsIconList
        .flatMap { it.componentNames }
        .map { it.component.flattenToString() }
        .toSet()

    return systemPackageList
        .filter { systemApp ->
            systemApp.component.flattenToString() !in themedComponentStrings
        }
}
