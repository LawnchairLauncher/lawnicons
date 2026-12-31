/*
 * Copyright 2024 Lawnchair Launcher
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

package app.lawnchair.lawnicons.ui.components.home.iconpreview

import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.DisableSelection
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SheetValue
import androidx.compose.material3.Text
import androidx.compose.material3.rememberBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.lawnchair.lawnicons.R
import app.lawnchair.lawnicons.data.model.Component
import app.lawnchair.lawnicons.data.model.IconInfo
import app.lawnchair.lawnicons.ui.components.IconLink
import app.lawnchair.lawnicons.ui.components.core.ListRow
import app.lawnchair.lawnicons.ui.theme.icon.Github
import app.lawnchair.lawnicons.ui.theme.icon.LawnIcons
import app.lawnchair.lawnicons.ui.theme.icon.ShareIcon
import app.lawnchair.lawnicons.ui.util.Constants
import app.lawnchair.lawnicons.ui.util.PreviewLawnicons
import app.lawnchair.lawnicons.ui.util.PreviewProviders
import app.lawnchair.lawnicons.ui.util.SampleData

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun IconInfoSheet(
    iconInfo: IconInfo,
    modifier: Modifier = Modifier,
    isPopupShown: (Boolean) -> Unit,
) {
    val context = LocalContext.current

    val sheetState = rememberBottomSheetState(
        initialValue = SheetValue.Hidden,
        enabledValues = setOf(SheetValue.Hidden, SheetValue.Expanded),
    )

    val groupedComponents = remember {
        iconInfo.componentNames
            .groupBy { it.label }
            .map { (label, components) ->
                label to components.map { it.component }
            }
    }

    val githubName = iconInfo.drawableName.replace(
        oldValue = "_foreground",
        newValue = "",
    )

    val shareContents = rememberSaveable {
        getShareContents(githubName, groupedComponents)
    }

    ModalBottomSheet(
        onDismissRequest = {
            isPopupShown(false)
        },
        sheetState = sheetState,
        contentWindowInsets = {
            WindowInsets(0.dp)
        },
        modifier = modifier,
    ) {
        SelectionContainer {
            LazyColumn(
                modifier = Modifier.fillMaxWidth(),
            ) {
                item {
                    DisableSelection {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.Center,
                        ) {
                            if (LocalInspectionMode.current) {
                                Icon(
                                    iconInfo.fallbackImage,
                                    contentDescription = iconInfo.drawableName,
                                    modifier = Modifier.size(250.dp),
                                    tint = MaterialTheme.colorScheme.onBackground,
                                )
                            } else {
                                Icon(
                                    painterResource(id = iconInfo.drawableId),
                                    contentDescription = iconInfo.drawableName,
                                    modifier = Modifier.size(250.dp),
                                    tint = MaterialTheme.colorScheme.onBackground,
                                )
                            }
                        }
                    }
                }
                item {
                    DisableSelection {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.Center,
                        ) {
                            IconLink(
                                imageVector = LawnIcons.Github,
                                label = stringResource(id = R.string.view_on_github),
                                url = "${Constants.GITHUB}?file=svgs/$githubName.svg",
                            )
                            Spacer(Modifier.width(16.dp))
                            IconLink(
                                imageVector = LawnIcons.ShareIcon,
                                label = stringResource(id = R.string.share),
                                onClick = {
                                    val intent = Intent().apply {
                                        action = Intent.ACTION_SEND
                                        putExtra(Intent.EXTRA_TEXT, shareContents)
                                        type = "text/plain"
                                    }

                                    val shareIntent = Intent.createChooser(intent, null)
                                    context.startActivity(shareIntent)
                                },
                            )
                        }
                    }
                }
                item {
                    DisableSelection {
                        LinkHeader(
                            label = stringResource(id = R.string.drawable),
                        )
                    }
                }
                item {
                    DisableSelection {
                        ListRow(
                            label = {
                                Text(githubName)
                            },
                            description = {
                                Text(
                                    text = stringResource(R.string.icon_info_outdated_warning),
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            },
                        )
                    }
                }
                item {
                    Spacer(Modifier.height(16.dp))
                }
                item {
                    DisableSelection {
                        LinkHeader(
                            label = stringResource(id = R.string.mapped_components),
                        )
                    }
                }
                items(groupedComponents) { (label, componentName) ->
                    IconInfoListRow(label, componentName)
                }
                item {
                    Spacer(Modifier.height(24.dp))
                }
                item {
                    Spacer(Modifier.navigationBarsPadding())
                }
            }
        }
    }
}

private fun getShareContents(
    githubName: String,
    groupedComponents: List<Pair<String, List<Component>>>,
): String {
    val formattedComponents =
        groupedComponents.joinToString(separator = "\n") { (group, components) ->
            val componentList = components.joinToString(separator = "\n") {
                it.flattenToString()
            }
            "$group:\n$componentList"
        }
    return "Drawable: $githubName\n\nMapped components: \n$formattedComponents"
}

@Composable
private fun LinkHeader(
    label: String,
    modifier: Modifier = Modifier,
) {
    Text(
        text = label,
        style = MaterialTheme.typography.titleSmall,
        color = MaterialTheme.colorScheme.primary,
        modifier = modifier.padding(start = 16.dp, bottom = 6.dp),
    )
}

@Composable
private fun IconInfoListRow(
    label: String,
    componentNames: List<Component>,
) {
    Column {
        ListRow(
            label = {
                Text(
                    text = label,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            },
            description = {
                Spacer(Modifier.height(4.dp))
                Column {
                    componentNames.forEach {
                        Text(
                            text = it.flattenToString(),
                            maxLines = 2,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Spacer(Modifier.height(6.dp))
                    }
                }
            },
        )
        Spacer(Modifier.height(8.dp))
    }
}

@PreviewLawnicons
@Composable
private fun IconInfoPopupPreview() {
    val showPopup = remember { mutableStateOf(true) }
    PreviewProviders {
        IconInfoSheet(
            iconInfo = SampleData.iconInfoSample,
        ) {
            showPopup.value = it
        }
    }
}
