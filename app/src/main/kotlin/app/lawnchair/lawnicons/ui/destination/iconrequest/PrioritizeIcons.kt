/*
 * Copyright 2026 Lawnchair Launcher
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

package app.lawnchair.lawnicons.ui.destination.iconrequest

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.BottomAppBarDefaults
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FlexibleBottomAppBar
import androidx.compose.material3.Icon
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SegmentedListItem
import androidx.compose.material3.Snackbar
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.Text
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.rememberVectorPainter
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.platform.LocalResources
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation3.runtime.EntryProviderScope
import androidx.navigation3.runtime.NavKey
import app.lawnchair.lawnicons.R
import app.lawnchair.lawnicons.data.model.Component
import app.lawnchair.lawnicons.data.model.SystemIconInfo
import app.lawnchair.lawnicons.ui.components.core.LawniconsScaffold
import app.lawnchair.lawnicons.ui.components.core.ListRowDefaults
import app.lawnchair.lawnicons.ui.components.core.ListRowDescription
import app.lawnchair.lawnicons.ui.theme.adaptiveSurfaceColor
import app.lawnchair.lawnicons.ui.theme.adaptiveSurfaceContainerColor
import app.lawnchair.lawnicons.ui.theme.buttonShapes
import app.lawnchair.lawnicons.ui.theme.icon.AppIcon
import app.lawnchair.lawnicons.ui.theme.icon.LawnIcons
import app.lawnchair.lawnicons.ui.theme.icon.Minus
import app.lawnchair.lawnicons.ui.theme.icon.Plus
import app.lawnchair.lawnicons.ui.theme.iconButtonShapes
import app.lawnchair.lawnicons.ui.toContentKey
import app.lawnchair.lawnicons.ui.util.LocalSharedViewModelStoreOwner
import app.lawnchair.lawnicons.ui.util.PreviewLawnicons
import app.lawnchair.lawnicons.ui.util.PreviewProviders
import app.lawnchair.lawnicons.ui.util.SampleData
import app.lawnchair.lawnicons.ui.util.SharedViewModelStoreNavEntryDecorator
import coil.compose.AsyncImage
import dev.zacsweers.metrox.viewmodel.metroViewModel
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable

@Serializable
data object PrioritizeIcons : NavKey

fun EntryProviderScope<NavKey>.prioritizeIconsDestination(
    isExpandedScreen: Boolean,
    onBack: () -> Unit,
) {
    entry<PrioritizeIcons>(
        metadata = SharedViewModelStoreNavEntryDecorator.parent(
            IconRequest.toContentKey(),
        ),
    ) {
        PrioritizeIcons(
            onBack = onBack,
            isExpandedScreen = isExpandedScreen,
        )
    }
}

@Composable
private fun PrioritizeIcons(
    isExpandedScreen: Boolean,
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: IconRequestViewModel = metroViewModel(
        viewModelStoreOwner = LocalSharedViewModelStoreOwner.current,
    ),
) {
    val context = LocalContext.current

    val selectedIcons by viewModel.selectedIcons.collectAsStateWithLifecycle()
    val iconPoints by viewModel.iconPoints.collectAsStateWithLifecycle()
    val totalPoints by viewModel.totalPoints.collectAsStateWithLifecycle()
    val isSavingInProgress by viewModel.isSavingInProgress.collectAsStateWithLifecycle()

    val snackbarHostState = remember { SnackbarHostState() }

    PrioritizeIconsScreen(
        selectedIcons = selectedIcons,
        iconPoints = iconPoints,
        totalPoints = totalPoints,
        isSavingInProgress = isSavingInProgress,
        onAddPoint = viewModel::addPoint,
        onRemovePoint = viewModel::removePoint,
        onRequest = { viewModel.requestIcons(context) },
        onBack = onBack,
        isExpandedScreen = isExpandedScreen,
        snackbarHostState = snackbarHostState,
        modifier = modifier,
    )
}

@Composable
private fun PrioritizeIconsScreen(
    selectedIcons: List<SystemIconInfo>,
    iconPoints: Map<Component, Int>,
    totalPoints: Int,
    isSavingInProgress: Boolean,
    onAddPoint: (SystemIconInfo) -> IconPriorityStatus,
    onRemovePoint: (SystemIconInfo) -> Unit,
    onRequest: () -> Unit,
    onBack: () -> Unit,
    isExpandedScreen: Boolean,
    snackbarHostState: SnackbarHostState,
    modifier: Modifier = Modifier,
) {
    val scrollBehavior = BottomAppBarDefaults.exitAlwaysScrollBehavior()
    val coroutineScope = rememberCoroutineScope()

    LawniconsScaffold(
        title = stringResource(R.string.icons_you_need_most),
        isExpandedScreen = isExpandedScreen,
        onBack = onBack,
        modifier = modifier.nestedScroll(scrollBehavior.nestedScrollConnection),
        snackbarHost = {
            SnackbarHost(snackbarHostState) {
                SwipeToDismissBox(
                    state = rememberSwipeToDismissBoxState(),
                    backgroundContent = {},
                    onDismiss = {
                        coroutineScope.launch {
                            snackbarHostState.currentSnackbarData?.dismiss()
                        }
                    },
                ) {
                    Snackbar(it)
                }
            }
        },
        bottomBar = {
            FlexibleBottomAppBar(
                containerColor = MaterialTheme.colorScheme.surfaceContainerHigh,
            ) {
                Button(
                    onClick = onRequest,
                    enabled = totalPoints == IconPriorityConfig.MAX_TOTAL_POINTS && !isSavingInProgress,
                    shapes = buttonShapes,
                    contentPadding = ButtonDefaults.ContentPadding,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(stringResource(R.string.send_email))
                }
            }
        },
    ) { paddingValues ->
        LazyColumn(
            contentPadding = paddingValues,
        ) {
            item {
                val textMeasurer = rememberTextMeasurer()
                val density = LocalDensity.current
                val textStyle = MaterialTheme.typography.headlineLarge

                val maxWidth = remember(textStyle) {
                    with(density) {
                        textMeasurer.measure("11", textStyle).size.width.toDp()
                    }
                }

                SegmentedListItem(
                    content = {
                        ListRowDescription(
                            stringResource(
                                R.string.spread_points_description,
                                IconPriorityConfig.MAX_TOTAL_POINTS,
                            ),
                        )
                    },
                    leadingContent = {
                        Text(
                            (IconPriorityConfig.MAX_TOTAL_POINTS - totalPoints).toString(),
                            textAlign = TextAlign.Center,
                            style = textStyle,
                            modifier = Modifier.padding(horizontal = 2.dp).width(maxWidth),
                        )
                    },
                    colors = ListItemDefaults.segmentedColors(
                        containerColor = adaptiveSurfaceContainerColor,
                    ),
                    shapes = ListItemDefaults.segmentedShapes(1, 1),
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(horizontal = ListRowDefaults.basePadding),
                )
            }
            item {
                Spacer(Modifier.height(8.dp))
            }
            items(selectedIcons) { systemIconInfo ->
                val points = iconPoints[systemIconInfo.component] ?: 0
                val resources = LocalResources.current

                PrioritizeIconRow(
                    systemIconInfo = systemIconInfo,
                    points = points,
                    onAddPoint = {
                        val status = onAddPoint(systemIconInfo)
                        val error = status.getErrorMessage(resources)
                        if (error != null && snackbarHostState.currentSnackbarData == null) {
                            coroutineScope.launch {
                                snackbarHostState.showSnackbar(
                                    message = error,
                                    duration = SnackbarDuration.Short,
                                )
                            }
                        }
                    },
                    onRemovePoint = { onRemovePoint(systemIconInfo) },
                )
            }
        }
    }
}

@Composable
private fun PrioritizeIconRow(
    systemIconInfo: SystemIconInfo,
    points: Int,
    onAddPoint: () -> Unit,
    onRemovePoint: () -> Unit,
    modifier: Modifier = Modifier,
) {
    ListItem(
        colors = ListItemDefaults.colors(
            containerColor = adaptiveSurfaceColor,
        ),
        modifier = modifier,
        content = {
            Text(
                text = systemIconInfo.label,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.titleMedium,
            )
        },
        supportingContent = {
            Text(
                text = pluralStringResource(R.plurals.points_count, points, points),
                style = MaterialTheme.typography.bodyMedium,
                color = when (points) {
                    0 -> MaterialTheme.colorScheme.onSurfaceVariant
                    else -> MaterialTheme.colorScheme.secondary
                },
            )
        },
        leadingContent = {
            AsyncImage(
                model = systemIconInfo.drawable,
                contentDescription = null,
                placeholder = if (LocalInspectionMode.current) rememberVectorPainter(LawnIcons.AppIcon) else null,
                modifier = Modifier
                    .requiredSize(48.dp)
                    .clip(MaterialTheme.shapes.small),
            )
        },
        trailingContent = {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                AnimatedVisibility(points > 0, enter = fadeIn(), exit = fadeOut()) {
                    FilledTonalIconButton(
                        onClick = onRemovePoint,
                        shapes = iconButtonShapes,
                    ) {
                        Icon(
                            imageVector = LawnIcons.Minus,
                            contentDescription = stringResource(R.string.remove_point),
                        )
                    }
                }
                FilledTonalIconButton(
                    onClick = onAddPoint,
                    shapes = iconButtonShapes,
                ) {
                    Icon(
                        imageVector = LawnIcons.Plus,
                        contentDescription = stringResource(R.string.add_point),
                    )
                }
            }
        },
    )
}

@Composable
private fun PrioritizeIconsScreenPreviewContent(
    initialPoints: Map<Component, Int>,
    isExpandedScreen: Boolean,
) {
    var iconPoints by remember { mutableStateOf(initialPoints) }
    val totalPoints = iconPoints.values.sum()
    val snackbarHostState = remember { SnackbarHostState() }

    PrioritizeIconsScreen(
        selectedIcons = SampleData.iconRequestList,
        iconPoints = iconPoints,
        totalPoints = totalPoints,
        isSavingInProgress = false,
        onAddPoint = { icon ->
            val currentPoints = iconPoints[icon.component] ?: 0
            val currentTotal = iconPoints.values.sum()
            val prioritizedCount = iconPoints.count { it.value > 0 }
            when {
                currentTotal >= IconPriorityConfig.MAX_TOTAL_POINTS -> {
                    IconPriorityStatus.AssignedAllPoints
                }

                currentPoints >= IconPriorityConfig.MAX_POINTS_PER_ICON -> {
                    IconPriorityStatus.ExceedPointLimitPerIcon
                }

                prioritizedCount >= IconPriorityConfig.MAX_PRIORITIZED_ICONS && currentPoints == 0 -> {
                    IconPriorityStatus.ExceedPriorityIconCountLimit
                }

                else -> {
                    iconPoints = iconPoints + (icon.component to currentPoints + 1)
                    IconPriorityStatus.Valid
                }
            }
        },
        onRemovePoint = { icon ->
            val currentPoints = iconPoints[icon.component] ?: 0
            if (currentPoints > 0) {
                val newPoints = currentPoints - 1
                iconPoints = if (newPoints == 0) iconPoints - icon.component else iconPoints + (icon.component to newPoints)
            }
        },
        onRequest = {},
        onBack = {},
        isExpandedScreen = isExpandedScreen,
        snackbarHostState = snackbarHostState,
    )
}

@PreviewLawnicons
@Composable
private fun PrioritizeIconsScreenPreview() {
    PreviewProviders {
        PrioritizeIconsScreenPreviewContent(
            initialPoints = mapOf(SampleData.iconRequestList[0].component to 3),
            isExpandedScreen = false,
        )
    }
}

@PreviewLawnicons
@Composable
private fun PrioritizeIconsScreenPreviewExpanded() {
    PreviewProviders {
        PrioritizeIconsScreenPreviewContent(
            initialPoints = mapOf(
                SampleData.iconRequestList[0].component to 5,
                SampleData.iconRequestList[1].component to 3,
            ),
            isExpandedScreen = true,
        )
    }
}
